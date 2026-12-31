from datetime import datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from html import escape
import csv
import hmac
import re
from io import BytesIO, StringIO
from functools import wraps
import smtplib
import ssl
import unicodedata
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from sqlalchemy import func, or_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import joinedload
from werkzeug.utils import secure_filename
from cloudinary.exceptions import Error as CloudinaryError

from app.auction_reminders import _mail_configuration, send_due_auction_outbid_notifications
from app.database import db
from app.money import CURRENCY_SYMBOLS
from app.payments import auction_payment_breakdown, awarded_units
from app.mail_message import transactional_message
from app.photo_storage import discard_uploaded_photos, upload_photo
from models.auction import Auction
from models.auction_closing_reminder import AuctionClosingReminder
from models.auction_completion_notification import AuctionCompletionNotification
from models.auction_favorite import AuctionFavorite
from models.auction_group import AuctionGroup
from models.auction_image import CAROUSEL_SIZE, AuctionImage
from models.auction_outbid_notification import AuctionOutbidNotification
from models.auction_payment import AuctionPayment
from models.bid import Bid
from models.user import User
from .security import csrf_protect
from .account import _parse_units, _winning_amount


private_area_bp = Blueprint("private_area", __name__, url_prefix="/area-privada")
MAX_IMAGE_SIZE = 8 * 1024 * 1024
MAX_PRICE = Decimal("9999999999.99")
MAX_AUCTION_DURATION = timedelta(days=30)
URUGUAY_TZ = ZoneInfo("America/Montevideo")
ALLOWED_IMAGE_TYPES = {
    "jpeg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "gif": "image/gif",
}


def _closing_datetime(closes_on: str) -> datetime:
    closing_date = datetime.strptime(closes_on, "%Y-%m-%d").date()
    local_close = datetime.combine(closing_date, time(hour=22), tzinfo=URUGUAY_TZ)
    return local_close.astimezone(timezone.utc).replace(tzinfo=None)


def _exceeds_max_closing_date(starts_at: datetime, closes_at: datetime) -> bool:
    # Online lots always close at 22:00, so the limit counts Uruguay calendar days.
    start_date, close_date = (
        value.replace(tzinfo=timezone.utc).astimezone(URUGUAY_TZ).date()
        for value in (starts_at, closes_at)
    )
    return close_date - start_date > MAX_AUCTION_DURATION


def _local_datetime(value: str) -> datetime:
    local = datetime.strptime(value, "%Y-%m-%dT%H:%M").replace(tzinfo=URUGUAY_TZ)
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def private_area_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not current_app.config.get("PRIVATE_AREA_PASSWORD"):
            current_app.logger.error("PASSWORD_AREA_PRIVADA is not configured.")
            abort(503, description="El área privada no está configurada.")
        if not session.get("private_area_authenticated"):
            return redirect(url_for("private_area.login"))
        return view(*args, **kwargs)

    return wrapped


def _image_content_type(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return ALLOWED_IMAGE_TYPES["jpeg"]
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ALLOWED_IMAGE_TYPES["png"]
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ALLOWED_IMAGE_TYPES["gif"]
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return ALLOWED_IMAGE_TYPES["webp"]
    return None


def _uploaded_photos(field: str = "photos") -> list[AuctionImage] | None:
    pending = []
    for uploaded in request.files.getlist(field):
        if not uploaded.filename:
            continue
        data = uploaded.stream.read(MAX_IMAGE_SIZE + 1)
        if len(data) > MAX_IMAGE_SIZE:
            flash("Cada foto puede pesar como máximo 8 MB.", "danger")
            return None
        content_type = _image_content_type(data)
        if content_type is None:
            flash("Usá fotos JPG, PNG, GIF o WebP.", "danger")
            return None
        filename = secure_filename(uploaded.filename) or "foto"
        pending.append((filename[:255], content_type, data))
    photos = []
    try:
        for filename, content_type, data in pending:
            url, public_id = upload_photo(data)
            photos.append(AuctionImage(
                filename=filename, content_type=content_type,
                cloud_url=url, cloud_public_id=public_id,
            ))
    except (CloudinaryError, OSError, ValueError):
        current_app.logger.exception("No se pudieron subir fotos a Cloudinary.")
        discard_uploaded_photos(photos)
        flash("No se pudieron subir las fotos. Intentá nuevamente.", "danger")
        return None
    return photos


def _commit_auction():
    try:
        db.session.commit()
        return True
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("No se pudo guardar el lote.")
        flash("No se pudo guardar el lote. Intentá nuevamente.", "danger")
        return False


def _featured_group_count(now: datetime) -> int:
    return (
        db.session.query(Auction.group_name)
        .filter(
            Auction.featured_on_home.is_(True),
            Auction.closes_at > now,
        )
        .distinct()
        .count()
    )


def _group_has_active_feature(group_name: str, now: datetime) -> bool:
    return (
        Auction.query.filter(
            Auction.group_name == group_name,
            Auction.featured_on_home.is_(True),
            Auction.closes_at > now,
        ).first()
        is not None
    )


def _feature_limit_message(group_name: str, now: datetime) -> str | None:
    featured_count = Auction.query.filter(
        Auction.group_name == group_name,
        Auction.featured_on_home.is_(True),
        Auction.closes_at > now,
    ).count()
    if featured_count >= 5:
        return "Cada grupo puede tener como máximo cinco lotes destacados."
    if not _group_has_active_feature(group_name, now) and _featured_group_count(now) >= 5:
        return "La portada admite como máximo cinco grupos de lotes."
    return None


@private_area_bp.route("", methods=["GET", "POST"])
@csrf_protect
def login():
    configured_password = current_app.config.get("PRIVATE_AREA_PASSWORD")
    if not configured_password:
        current_app.logger.error("PASSWORD_AREA_PRIVADA is not configured.")
        abort(503, description="El área privada no está configurada.")

    if session.get("private_area_authenticated"):
        return redirect(url_for("private_area.dashboard"))

    if request.method == "POST":
        password = request.form.get("password", "")
        if hmac.compare_digest(
            password.encode("utf-8"), configured_password.encode("utf-8")
        ):
            session["private_area_authenticated"] = True
            session.permanent = True
            return redirect(url_for("private_area.dashboard"))
        flash("La contraseña ingresada no es correcta.", "danger")
    return render_template("private_login.html")


@private_area_bp.post("/salir")
@private_area_required
@csrf_protect
def logout():
    session.pop("private_area_authenticated", None)
    flash("Se cerró la sesión del área privada.", "info")
    return redirect(url_for("private_area.login"))


def _relaunch_stock(auction: Auction) -> tuple[int | None, int | None, str]:
    """Return (hard limit, suggested quantity, note) for republishing a lot.

    Only a paid sale limits the quantity: an unpaid winner may never complete it.
    """
    lot_id = auction.lot_identity_id or auction.id
    latest = (
        Auction.query.filter(
            or_(Auction.id == lot_id, Auction.lot_identity_id == lot_id)
        )
        .order_by(Auction.created_at.desc(), Auction.id.desc())
        .first()
    )
    total = latest.quantity
    if not latest.bid_count:
        return None, total, ""
    payment = AuctionPayment.query.filter_by(auction_id=latest.id).first()
    if payment is None:
        return None, None, f"Hubo ganador y todavía no registró la compra (había {total})."
    sold = total
    if latest.sale_mode == "units":
        sold = awarded_units(total, latest.sale_mode, payment.units)
    if payment.status == "paid":
        remaining = max(total - (total if sold is None else sold), 0)
        return remaining, remaining, f"Venta pagada: quedan {remaining} de {total}."
    if sold is None:
        return None, None, f"El ganador todavía no eligió la cantidad (había {total})."
    return None, total - sold or None, f"Pago pendiente por {sold} de {total}."


def _search_text(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value.casefold())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def _matches_search(auction: Auction, words: list[str]) -> bool:
    text = _search_text(
        f"{auction.display_lot_number} {auction.title} {auction.description}"
    )
    return all(word in text for word in words)


@private_area_bp.get("/panel")
@private_area_required
def dashboard():
    auctions = Auction.query.order_by(Auction.created_at.desc(), Auction.id.desc()).all()
    groups = AuctionGroup.query.order_by(AuctionGroup.name.asc()).all()
    lots_by_group = {group.id: {} for group in groups}
    for auction in auctions:
        lot_id = auction.lot_identity_id or auction.id
        lots_by_group[auction.group_id].setdefault(lot_id, []).append(auction)
    search = request.args.get("q", "").strip()
    listed_groups = groups
    if search:
        words = _search_text(search).split()
        lots_by_group = {
            group_id: {
                lot_id: rounds
                for lot_id, rounds in lots.items()
                if any(_matches_search(auction, words) for auction in rounds)
            }
            for group_id, lots in lots_by_group.items()
        }
        listed_groups = [group for group in groups if lots_by_group[group.id]]
    visible_lot_count = sum(len(lots) for lots in lots_by_group.values())
    photo_counts = dict(
        db.session.query(AuctionImage.auction_id, func.count(AuctionImage.id))
        .group_by(AuctionImage.auction_id)
        .all()
    )
    return render_template(
        "private_dashboard.html",
        lots_by_group=lots_by_group,
        visible_lot_count=visible_lot_count,
        photo_counts=photo_counts,
        groups=groups,
        listed_groups=listed_groups,
        search=search,
        pending_verification_count=User.query.filter(
            or_(
                User.email_verified.is_(False),
                db.and_(User.identity_approved.is_(False), User.identity_denied.is_(False)),
            )
        ).count(),
        min_start_time=(
            (datetime.now(timezone.utc) + timedelta(minutes=1))
            .astimezone(URUGUAY_TZ)
            .strftime("%Y-%m-%dT%H:%M")
        ),
        default_closes_on=(
            datetime.now(timezone.utc).astimezone(URUGUAY_TZ).date()
            + timedelta(days=2)
        ).isoformat(),
    )


@private_area_bp.get("/historial-pujas")
@private_area_required
def bid_history():
    bids = (
        Bid.query.options(joinedload(Bid.auction), joinedload(Bid.bidder))
        .order_by(Bid.created_at.desc(), Bid.id.desc())
        .all()
    )
    return render_template("private_bid_history.html", bids=bids)


@private_area_bp.get("/ventas")
@private_area_required
def sales():
    sales = _winning_sales()
    payments = _sale_payments([bid.auction_id for bid in sales])
    return render_template("private_sales.html", sales=sales, payments=payments)


def _winning_sales(auction_ids: list[int] | None = None) -> list[Bid]:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    query = (
        Bid.query.join(Auction)
        .options(joinedload(Bid.auction), joinedload(Bid.bidder))
        .filter(Auction.closes_at <= now)
    )
    if auction_ids is not None:
        query = query.filter(Auction.id.in_(auction_ids))
    closed_bids = (
        query
        .order_by(
            Bid.auction_id.asc(),
            Bid.amount.desc(),
            Bid.created_at.asc(),
            Bid.id.asc(),
        )
        .all()
    )
    winning_bids = {}
    for bid in closed_bids:
        winning_bids.setdefault(bid.auction_id, bid)
    return sorted(
        winning_bids.values(),
        key=lambda bid: (bid.auction.closes_at, bid.auction.id),
        reverse=True,
    )


def _sale_payments(auction_ids: list[int]) -> dict[int, AuctionPayment]:
    return {
        payment.auction_id: payment
        for payment in AuctionPayment.query.filter(
            AuctionPayment.auction_id.in_(auction_ids)
        ).all()
    }


def _csv_text(value: str | None) -> str:
    text = value or ""
    if text.startswith(("\t", "\r", "\n")) or text.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


@private_area_bp.post("/ventas/exportar")
@private_area_required
@csrf_protect
def export_sales():
    try:
        auction_ids = list(dict.fromkeys(int(value) for value in request.form.getlist("auction_ids")))
    except ValueError:
        flash("La selección de ventas no es válida.", "danger")
        return redirect(url_for("private_area.sales"))
    if not auction_ids or any(auction_id <= 0 for auction_id in auction_ids):
        flash("Seleccioná uno o más lotes vendidos.", "warning")
        return redirect(url_for("private_area.sales"))
    action = request.form.get("action")
    if action not in {"print", "download"}:
        abort(400)
    sales = _winning_sales(auction_ids)
    if len(sales) != len(auction_ids):
        flash("La selección contiene lotes que ya no están vendidos o no existen.", "danger")
        return redirect(url_for("private_area.sales"))
    payments = _sale_payments(auction_ids)
    totals = {}
    units = {}
    for bid in sales:
        auction = bid.auction
        payment = payments.get(auction.id)
        units[auction.id] = awarded_units(
            auction.quantity, auction.sale_mode, payment.units if payment else None
        )
        totals[auction.id] = None if units[auction.id] is None else auction_payment_breakdown(
            bid.amount, units[auction.id], auction.sale_mode, auction.commission_percent
        )[2]

    if action == "print":
        response = current_app.make_response(render_template(
            "private_sales_print.html", sales=sales, payments=payments, totals=totals,
            units=units,
        ))
    else:
        output = StringIO(newline="")
        writer = csv.writer(output, delimiter=";")
        writer.writerow(["Cierre (Uruguay)", "Grupo", "Lote", "Artículo", "Modalidad",
                         "Cantidad", "Oferta ganadora", "Moneda", "Comisión (%)",
                         "Total con comisión", "Adjudicado a", "Correo", "Teléfono", "Pago",
                         "Unidades adjudicadas"])
        for bid in sales:
            auction = bid.auction
            payment = payments.get(auction.id)
            writer.writerow([
                auction.closes_at_montevideo.strftime("%d/%m/%Y %H:%M"),
                _csv_text(auction.group_name), _csv_text(auction.display_lot_number),
                _csv_text(auction.title), "Por unidades" if auction.sale_mode == "units" else "Lote completo",
                auction.quantity, bid.amount, auction.currency,
                auction.commission_percent, totals[auction.id],
                _csv_text(bid.bidder.full_name or bid.bidder.username),
                _csv_text(bid.bidder.email), _csv_text(bid.bidder.phone),
                "Pagado" if payment and payment.status == "paid" else "Pendiente",
                (units[auction.id] or "A elegir") if auction.sale_mode == "units" else "",
            ])
        response = send_file(
            BytesIO(output.getvalue().encode("utf-8-sig")), mimetype="text/csv",
            as_attachment=True, download_name="ventas.csv",
        )
    response.headers["Cache-Control"] = "no-store"
    return response


@private_area_bp.post("/ventas/<int:auction_id>/pago")
@private_area_required
@csrf_protect
def update_sale_payment(auction_id: int):
    auction = db.session.execute(
        db.select(Auction).where(Auction.id == auction_id).with_for_update()
    ).scalar_one_or_none()
    if auction is None:
        abort(404)
    closes_at = auction.closes_at
    if closes_at.tzinfo is None:
        closes_at = closes_at.replace(tzinfo=timezone.utc)
    if closes_at > datetime.now(timezone.utc):
        abort(404)
    winner = (
        Bid.query.filter_by(auction_id=auction.id)
        .order_by(Bid.amount.desc(), Bid.created_at.asc(), Bid.id.asc())
        .first()
    )
    if winner is None:
        abort(404)
    status = request.form.get("status")
    if status not in {"paid", "pending"}:
        abort(400)
    payment = AuctionPayment.query.filter_by(auction_id=auction.id).first()
    units = payment.units if payment else None
    if auction.sale_mode == "units" and units is None:
        units = (
            1 if auction.quantity == 1
            else _parse_units(request.form.get("units", ""), auction)
        )
        if units is None:
            flash(f"Indicá cuántas unidades lleva (de 1 a {auction.quantity}).", "warning")
            return redirect(url_for("private_area.sales"))
    if payment is None:
        payment = AuctionPayment(
            auction=auction,
            user_id=winner.user_id,
            method="not_specified",
            amount=_winning_amount(auction, units),
            units=units,
            status=status,
        )
        db.session.add(payment)
    else:
        if payment.units != units:
            payment.units = units
            payment.amount = _winning_amount(auction, units)
        payment.status = status
    db.session.commit()
    flash("El estado de pago se actualizó correctamente.", "success")
    return redirect(url_for("private_area.sales"))


@private_area_bp.post("/ventas/reintentar-avisos")
@private_area_required
@csrf_protect
def retry_outbid_notifications():
    try:
        sent = send_due_auction_outbid_notifications()
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Could not retry all pending outbid notifications.")
        flash("No se pudieron enviar todos los avisos pendientes. Revisá los registros.", "danger")
    else:
        flash(f"Avisos de puja superada enviados: {sent}.", "success")
    return redirect(url_for("private_area.sales"))


@private_area_bp.post("/ventas/enviar-correo-prueba")
@private_area_required
@csrf_protect
def send_winner_test_email():
    recipient = request.form.get("recipient", "inforemateonline@gmail.com").strip()
    if len(recipient) > 254 or not re.fullmatch(r"[^\s@<>(),;:]+@[^\s@<>(),;:]+\.[^\s@<>(),;:]+", recipient):
        flash("Ingresá una dirección de correo válida para la prueba.", "danger")
        return redirect(url_for("private_area.sales"))
    try:
        host, port, username, password, sender, base_url = _mail_configuration()
    except RuntimeError:
        current_app.logger.exception(
            "Could not configure the winner test email from environment settings."
        )
        flash(
            "No se pudo preparar el correo de prueba. Revisá la configuración SMTP "
            "y PUBLIC_BASE_URL en Render.",
            "danger",
        )
        return redirect(url_for("private_area.sales"))
    auction_url = urljoin(base_url.rstrip("/") + "/", "subastas-activas")
    amount = "$U 1,500.00"
    total = "$U 1,800.00"
    subject = "¡Ganaste la subasta! · Lote de prueba DEMO-001"
    text_body = (
        "Hola:\n\n"
        "¡Felicitaciones! Ganaste la subasta del lote de prueba DEMO-001.\n\n"
        "Artículo: Ejemplo de lote ganado\n"
        "Oferta ganadora: $U 1,500.00\n"
        "Comisión (20%): $U 300.00\n"
        "Total de ejemplo: $U 1,800.00\n"
        "Método de pago: todavía no registrado\n\n"
        f"Podés ver los remates en curso acá: {auction_url}\n\n"
        "Este es un correo de prueba. No se creó una subasta, puja ni pago real.\n\n"
        "Remate Martínez"
    )
    message = transactional_message(sender, recipient, subject)
    message.set_content(text_body)
    message.add_alternative(
        "<!doctype html><html lang=\"es\"><body style=\"margin:0;padding:24px;"
        "background:#f2f5f8;font-family:Arial,sans-serif;color:#1f2937\">"
        "<main style=\"max-width:600px;margin:auto;padding:28px;background:#fff;"
        "border-radius:12px\"><p style=\"margin:0 0 8px;color:#64748b\">"
        "REMATE MARTÍNEZ</p><h1 style=\"margin:0 0 16px;font-size:24px\">"
        "¡Ganaste la subasta!</h1><p style=\"display:inline-block;padding:7px 12px;"
        "border-radius:20px;background:#e8f1fb;color:#064584\"><strong>"
        "Lote de prueba DEMO-001</strong></p><h2 style=\"font-size:20px\">"
        "Ejemplo de lote ganado</h2><p>¡Felicitaciones! Tu oferta fue la ganadora.</p>"
        "<table style=\"width:100%;border-collapse:collapse\">"
        "<tr><td style=\"padding:8px 0\">Oferta ganadora</td>"
        f"<td style=\"padding:8px 0;text-align:right\"><strong>{amount}</strong></td></tr>"
        "<tr><td style=\"padding:8px 0\">Comisión (20%)</td>"
        "<td style=\"padding:8px 0;text-align:right\">$U 300.00</td></tr>"
        "<tr><td style=\"padding:8px 0;border-top:1px solid #e5e7eb\">"
        "<strong>Total de ejemplo</strong></td>"
        f"<td style=\"padding:8px 0;text-align:right;border-top:1px solid #e5e7eb\">"
        f"<strong>{total}</strong></td></tr></table>"
        "<p>Método de pago: todavía no registrado.</p>"
        f"<p style=\"margin:24px 0\"><a href=\"{escape(auction_url, quote=True)}\" "
        "style=\"display:inline-block;padding:12px 18px;background:#064584;"
        "color:white;text-decoration:none;border-radius:6px\">Ver remates en curso</a></p>"
        "<p style=\"padding:12px;background:#fff8e6;border-radius:6px\">"
        "<strong>Correo de prueba:</strong> no se creó una subasta, puja ni pago real."
        "</p><hr style=\"border:0;border-top:1px solid #e5e7eb\">"
        "<p style=\"margin-bottom:0;color:#64748b\">Remate Martínez</p>"
        "</main></body></html>",
        subtype="html",
    )

    try:
        direct_tls = request.form.get("direct_tls") == "1" and host == "smtp.gmail.com"
        if direct_tls:
            connection = smtplib.SMTP_SSL(
                host, 465, timeout=30, context=ssl.create_default_context()
            )
        else:
            connection = smtplib.SMTP(host, port, timeout=30)
        with connection as mail_server:
            if not direct_tls:
                mail_server.starttls(context=ssl.create_default_context())
            mail_server.login(username, password)
            mail_server.send_message(message)
    except (OSError, smtplib.SMTPException):
        current_app.logger.exception("Could not send the winner test email.")
        flash(
            "No se pudo enviar el correo de prueba. Revisá la configuración SMTP.",
            "danger",
        )
    else:
        flash(f"Correo de prueba enviado a {recipient}.", "success")
    return redirect(url_for("private_area.sales"))


@private_area_bp.get("/clientes")
@private_area_required
def registered_customers():
    users = User.query.order_by(User.created_at.desc(), User.id.desc()).all()
    pending_users = [
        user for user in users
        if not user.email_verified or (not user.identity_approved and not user.identity_denied)
    ]
    return render_template("private_customers.html", users=users, pending_users=pending_users)


@private_area_bp.post("/clientes/<int:user_id>/aprobar-identidad")
@private_area_required
@csrf_protect
def approve_customer_identity(user_id: int):
    user = db.get_or_404(User, user_id)
    if not user.email_verified:
        flash("El cliente debe confirmar su correo antes de aprobar su identidad.", "warning")
    elif user.identity_denied:
        flash("El cliente debe solicitar una nueva revisión antes de aprobar su identidad.", "warning")
    elif not user.identity_approved:
        result = db.session.execute(
            db.update(User).where(
                User.id == user_id,
                User.email_verified.is_(True),
                User.identity_approved.is_(False),
                User.identity_denied.is_(False),
            ).values(identity_approved=True)
        )
        if result.rowcount:
            db.session.commit()
            flash("Identidad aprobada. El cliente ya puede ofertar.", "success")
        else:
            db.session.rollback()
            flash("El estado de la verificación cambió. Revisalo nuevamente.", "warning")
    return redirect(url_for("private_area.registered_customers"))


@private_area_bp.post("/clientes/<int:user_id>/denegar-identidad")
@private_area_required
@csrf_protect
def deny_customer_identity(user_id: int):
    db.get_or_404(User, user_id)
    result = db.session.execute(
        db.update(User).where(
            User.id == user_id,
            User.email_verified.is_(True),
            User.identity_approved.is_(False),
            User.identity_denied.is_(False),
        ).values(identity_denied=True)
    )
    if result.rowcount:
        db.session.commit()
        flash("Verificación denegada. El cliente puede solicitar una nueva revisión.", "success")
    else:
        db.session.rollback()
        flash("No se puede denegar esta verificación. Revisá su estado.", "warning")
    return redirect(url_for("private_area.registered_customers"))


@private_area_bp.post("/clientes/<int:user_id>/bloquear-compras")
@private_area_required
@csrf_protect
def block_customer_purchases(user_id: int):
    user = db.get_or_404(User, user_id)
    reason = request.form.get("reason", "").strip()
    if not reason or len(reason) > 1000 or "\x00" in reason:
        flash("Ingresá un motivo de 1 a 1000 caracteres, sin caracteres nulos.", "danger")
    elif not user.identity_approved:
        flash("Solo se pueden bloquear compras de clientes con identidad aprobada.", "warning")
    else:
        user.purchase_block_reason = reason
        db.session.commit()
        flash("Las compras del cliente están bloqueadas y el motivo se mostrará en su cuenta.", "success")
    return redirect(url_for("private_area.registered_customers"))


@private_area_bp.post("/clientes/<int:user_id>/habilitar-compras")
@private_area_required
@csrf_protect
def unblock_customer_purchases(user_id: int):
    user = db.get_or_404(User, user_id)
    if user.purchase_block_reason is None:
        flash("Las compras de este cliente no tienen un bloqueo administrativo.", "info")
    else:
        user.purchase_block_reason = None
        db.session.commit()
        flash("Se quitó el bloqueo administrativo de compras del cliente.", "success")
    return redirect(url_for("private_area.registered_customers"))


@private_area_bp.post("/lotes")
@private_area_required
@csrf_protect
def create_auction():
    title = request.form.get("title", "").strip()
    description = request.form.get("description", "").strip()
    lot_number = request.form.get("lot_number", "").strip()
    group_id = request.form.get("group_id", "").strip()
    sale_mode = request.form.get("sale_mode", "")
    start_mode = request.form.get("start_mode", "")
    is_in_person = request.form.get("is_in_person") == "on"
    currency = request.form.get("currency", "UYU")
    try:
        starting_price = (
            None if is_in_person
            else Decimal(request.form.get("starting_price", "").replace(",", "."))
        )
        commission_percent = Decimal(
            request.form.get("commission_percent", "0").replace(",", ".")
        )
        quantity = int(request.form.get("quantity", "1"))
    except (InvalidOperation, ValueError):
        flash("Revisá los valores de precio, comisión y cantidad.", "danger")
        return redirect(url_for("private_area.dashboard"))

    if not title or len(title) > 160 or not description:
        flash("El título y la descripción son obligatorios.", "danger")
        return redirect(url_for("private_area.dashboard"))
    if not lot_number or len(lot_number) > 40:
        flash("Ingresá un número de lote de hasta 40 caracteres.", "danger")
        return redirect(url_for("private_area.dashboard"))
    group = db.session.get(AuctionGroup, group_id) if group_id.isdigit() else None
    if group is None:
        flash("Creá un grupo de ventas y seleccionalo para el lote.", "danger")
        return redirect(url_for("private_area.dashboard"))
    if sale_mode not in {"lot", "units"}:
        flash("Seleccioná si se vende como lote o por unidades.", "danger")
        return redirect(url_for("private_area.dashboard"))
    if currency not in CURRENCY_SYMBOLS:
        flash("Seleccioná pesos uruguayos o dólares para el precio del lote.", "danger")
        return redirect(url_for("private_area.dashboard"))
    if starting_price is not None and (
        not starting_price.is_finite()
        or starting_price <= 0
        or starting_price > MAX_PRICE
    ):
        flash(
            "El precio base debe ser mayor que cero y no superar "
            "9.999.999.999,99 en la moneda seleccionada.",
            "danger",
        )
        return redirect(url_for("private_area.dashboard"))
    if (
        not commission_percent.is_finite()
        or commission_percent < 0
        or commission_percent > 100
    ):
        flash("La comisión debe estar entre 0% y 100%.", "danger")
        return redirect(url_for("private_area.dashboard"))
    if quantity < 1 or quantity > 2147483647:
        flash("La cantidad debe ser un número entero positivo válido.", "danger")
        return redirect(url_for("private_area.dashboard"))
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if is_in_person:
        try:
            starts_at = _local_datetime(request.form.get("starts_at", ""))
            closes_at = _local_datetime(request.form.get("closes_at", ""))
        except ValueError:
            flash("Ingresá fechas y horas válidas para el remate en el local.", "danger")
            return redirect(url_for("private_area.dashboard"))
        if starts_at <= now or closes_at <= starts_at:
            flash("El inicio debe ser futuro y la finalización posterior al inicio.", "danger")
            return redirect(url_for("private_area.dashboard"))
        if closes_at - starts_at > MAX_AUCTION_DURATION:
            flash("La duración no puede superar los 30 días.", "danger")
            return redirect(url_for("private_area.dashboard"))
    elif start_mode == "now":
        starts_at = now
    elif start_mode == "scheduled":
        try:
            local_start = datetime.strptime(
                request.form.get("starts_at", ""), "%Y-%m-%dT%H:%M"
            ).replace(tzinfo=URUGUAY_TZ)
        except ValueError:
            flash("Ingresá una fecha y hora de inicio válidas.", "danger")
            return redirect(url_for("private_area.dashboard"))
        starts_at = local_start.astimezone(timezone.utc).replace(tzinfo=None)
        if starts_at <= now:
            flash("La fecha de inicio programada debe ser futura.", "danger")
            return redirect(url_for("private_area.dashboard"))
    else:
        flash("Indicá si la subasta comienza ahora o en una fecha programada.", "danger")
        return redirect(url_for("private_area.dashboard"))

    if not is_in_person:
        try:
            closes_at = _closing_datetime(request.form.get("closes_on", ""))
        except ValueError:
            flash("Ingresá una fecha de cierre válida.", "danger")
            return redirect(url_for("private_area.dashboard"))
        if closes_at - starts_at < timedelta(hours=1) or _exceeds_max_closing_date(starts_at, closes_at):
            flash("La duración debe estar entre 1 hora y 30 días.", "danger")
            return redirect(url_for("private_area.dashboard"))

    duplicate_lot = Auction.query.filter_by(
        group_id=group.id, lot_number=lot_number
    ).first()
    if duplicate_lot:
        flash("Ese número de lote ya existe dentro del grupo seleccionado.", "danger")
        return redirect(url_for("private_area.dashboard"))

    featured_on_home = request.form.get("featured_on_home") == "on"
    if featured_on_home:
        feature_limit_message = _feature_limit_message(group.name, now)
        if feature_limit_message:
            flash(feature_limit_message, "danger")
            return redirect(url_for("private_area.dashboard"))

    photos = _uploaded_photos()
    if photos is None:
        return redirect(url_for("private_area.dashboard"))

    if starting_price is not None:
        starting_price = starting_price.quantize(Decimal("0.01"))
    auction = Auction(
        title=title,
        description=description,
        lot_number=lot_number,
        group_name=group.name,
        sales_group=group,
        starting_price=starting_price,
        current_price=starting_price,
        currency=currency,
        is_in_person=is_in_person,
        commission_percent=commission_percent.quantize(Decimal("0.01")),
        quantity=quantity,
        sale_mode=sale_mode,
        featured_on_home=featured_on_home,
        starts_at=starts_at,
        closes_at=closes_at,
        photos=photos,
    )
    db.session.add(auction)
    if not _commit_auction():
        return redirect(url_for("private_area.dashboard"))
    flash(f"El lote {lot_number} se publicó correctamente.", "success")
    return redirect(url_for("private_area.dashboard"))


@private_area_bp.route("/lotes/<int:auction_id>/editar", methods=["GET", "POST"])
@private_area_required
@csrf_protect
def edit_auction(auction_id: int):
    auction = db.get_or_404(Auction, auction_id)
    has_history = bool(_lots_with_history([auction.id]))
    groups = AuctionGroup.query.order_by(AuctionGroup.name.asc()).all()
    now = datetime.now(timezone.utc)
    can_relaunch = (
        not auction.is_in_person
        and not auction.is_active
        and not auction.is_upcoming
    )
    relaunch_starts_at = (now + timedelta(minutes=2)).replace(
        second=0, microsecond=0
    )
    relaunch_closes_on = (
        relaunch_starts_at.astimezone(URUGUAY_TZ).date() + timedelta(days=2)
    ).isoformat()
    stock_limit, stock_default, stock_note = (
        _relaunch_stock(auction) if can_relaunch else (None, None, "")
    )
    if request.method == "GET":
        return render_template(
            "private_auction_edit.html",
            auction=auction,
            groups=groups,
            has_history=has_history,
            can_relaunch=can_relaunch,
            stock_limit=stock_limit,
            stock_default=stock_default,
            stock_note=stock_note,
            relaunch_starts_at=relaunch_starts_at.astimezone(URUGUAY_TZ).strftime(
                "%Y-%m-%dT%H:%M"
            ),
            relaunch_closes_on=relaunch_closes_on,
            relaunch_min_start=(now + timedelta(minutes=1))
            .astimezone(URUGUAY_TZ)
            .strftime("%Y-%m-%dT%H:%M"),
        )

    if request.form.get("action") == "relaunch":
        if not can_relaunch:
            flash("Solo se pueden relanzar lotes cuyo remate ya finalizó.", "danger")
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))

        title = request.form.get("title", "").strip()
        description = request.form.get("description", "").strip()
        lot_number = request.form.get("lot_number", "").strip()
        sale_mode = request.form.get("sale_mode", "")
        start_mode = request.form.get("start_mode", "")
        try:
            commission_percent = Decimal(
                request.form.get("commission_percent", "").replace(",", ".")
            )
            quantity = int(request.form.get("quantity", ""))
        except (InvalidOperation, ValueError):
            flash("Revisá los datos del nuevo remate.", "danger")
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))

        group = auction.sales_group
        starting_price = auction.starting_price
        currency = auction.currency
        if not title or len(title) > 160 or not description:
            flash("El título y la descripción son obligatorios.", "danger")
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))
        if not lot_number or len(lot_number) > 40:
            flash("Ingresá un número de lote de hasta 40 caracteres.", "danger")
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))
        if group is None:
            flash("El lote no tiene un grupo de ventas válido.", "danger")
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))
        if sale_mode not in {"lot", "units"}:
            flash("Seleccioná si se vende como lote o por unidades.", "danger")
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))
        if currency not in CURRENCY_SYMBOLS:
            flash("Seleccioná pesos uruguayos o dólares para el precio del lote.", "danger")
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))
        if (
            not starting_price.is_finite()
            or starting_price <= 0
            or starting_price > MAX_PRICE
        ):
            flash(
                "El precio base debe ser mayor que cero y no superar "
                "9.999.999.999,99 en la moneda seleccionada.",
                "danger",
            )
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))
        if (
            not commission_percent.is_finite()
            or commission_percent < 0
            or commission_percent > 100
        ):
            flash("La comisión debe estar entre 0% y 100%.", "danger")
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))
        if quantity < 1 or quantity > 2147483647:
            flash("La cantidad debe ser un número entero positivo válido.", "danger")
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))
        if stock_limit is not None and quantity > stock_limit:
            flash(f"No se puede republicar esa cantidad. {stock_note}", "danger")
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))

        now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
        if start_mode == "now":
            starts_at_utc = now_utc
        elif start_mode == "scheduled":
            try:
                starts_at = datetime.strptime(
                    request.form.get("starts_at", ""), "%Y-%m-%dT%H:%M"
                ).replace(tzinfo=URUGUAY_TZ)
            except ValueError:
                flash("Ingresá una fecha y hora de inicio válidas.", "danger")
                return redirect(url_for("private_area.edit_auction", auction_id=auction.id))
            starts_at_utc = starts_at.astimezone(timezone.utc).replace(tzinfo=None)
            if starts_at_utc <= now_utc:
                flash("La fecha programada debe ser futura.", "danger")
                return redirect(url_for("private_area.edit_auction", auction_id=auction.id))
        else:
            flash("Indicá si el nuevo remate comienza ahora o próximamente.", "danger")
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))
        try:
            closes_at_utc = _closing_datetime(request.form.get("closes_on", ""))
        except ValueError:
            flash("Ingresá una fecha de cierre válida.", "danger")
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))
        if closes_at_utc - starts_at_utc < timedelta(hours=1) or _exceeds_max_closing_date(
            starts_at_utc, closes_at_utc
        ):
            flash("La duración debe estar entre 1 hora y 30 días.", "danger")
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))

        duplicate_lots = Auction.query.filter(
            Auction.group_id == group.id,
            Auction.lot_number == lot_number,
            Auction.id != auction.id,
        )
        if group.id == auction.group_id and lot_number == auction.lot_number:
            duplicate_lots = duplicate_lots.filter(Auction.closes_at > now_utc)
        if duplicate_lots.first():
            flash("Ese número de lote ya existe dentro del grupo seleccionado.", "danger")
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))
        if Auction.query.filter(
            Auction.group_id == group.id,
            Auction.id != auction.id,
            or_(
                Auction.id == (auction.lot_identity_id or auction.id),
                Auction.lot_identity_id == (auction.lot_identity_id or auction.id),
            ),
            Auction.closes_at > now_utc,
        ).first():
            flash("Este lote ya tiene una publicación activa o próxima.", "warning")
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))

        photos = _uploaded_photos()
        if photos is None:
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))
        copied_photos = [
            AuctionImage(
                filename=photo.filename,
                content_type=photo.content_type,
                data=photo.data,
                cloud_url=photo.cloud_url,
                cloud_public_id=photo.cloud_public_id,
            )
            for photo in auction.photos
        ]
        relaunch = Auction(
            title=title,
            description=description,
            lot_number=lot_number,
            group_name=group.name,
            sales_group=group,
            lot_identity_id=auction.lot_identity_id or auction.id,
            starting_price=starting_price.quantize(Decimal("0.01")),
            current_price=starting_price.quantize(Decimal("0.01")),
            currency=currency,
            commission_percent=commission_percent.quantize(Decimal("0.01")),
            quantity=quantity,
            sale_mode=sale_mode,
            featured_on_home=False,
            starts_at=starts_at_utc,
            closes_at=closes_at_utc,
            photos=copied_photos + photos,
        )
        db.session.add(relaunch)
        if not _commit_auction():
            return redirect(url_for("private_area.edit_auction", auction_id=auction_id))
        flash(f"El lote {lot_number} se publicó nuevamente en un nuevo remate.", "success")
        return redirect(url_for("private_area.dashboard"))

    title = request.form.get("title", "").strip()
    description = request.form.get("description", "").strip()
    if not title or len(title) > 160 or not description:
        flash("El título y la descripción son obligatorios.", "danger")
        return redirect(url_for("private_area.edit_auction", auction_id=auction.id))

    if has_history:
        group = auction.sales_group
        lot_number = auction.lot_number
        starting_price = auction.starting_price
        commission_percent = auction.commission_percent
        quantity = auction.quantity
        sale_mode = auction.sale_mode
        currency = auction.currency
        starts_at = auction.starts_at
        closes_at = auction.closes_at
    else:
        lot_number = request.form.get("lot_number", "").strip()
        group_id = request.form.get("group_id", "").strip()
        sale_mode = request.form.get("sale_mode", "")
        currency = request.form.get("currency", "UYU")
        try:
            starting_price = (
                None if auction.is_in_person
                else Decimal(request.form.get("starting_price", "").replace(",", "."))
            )
            commission_percent = Decimal(
                request.form.get("commission_percent", "").replace(",", ".")
            )
            quantity = int(request.form.get("quantity", ""))
        except (InvalidOperation, ValueError):
            flash("Revisá los valores de precio, comisión y cantidad.", "danger")
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))

        group = db.session.get(AuctionGroup, group_id) if group_id.isdigit() else None
        if not lot_number or len(lot_number) > 40:
            flash("Ingresá un número de lote de hasta 40 caracteres.", "danger")
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))
        if group is None:
            flash("Seleccioná un grupo de ventas válido.", "danger")
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))
        if sale_mode not in {"lot", "units"}:
            flash("Seleccioná si se vende como lote o por unidades.", "danger")
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))
        if currency not in CURRENCY_SYMBOLS:
            flash("Seleccioná pesos uruguayos o dólares para el precio del lote.", "danger")
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))
        if starting_price is not None and (
            not starting_price.is_finite()
            or starting_price <= 0
            or starting_price > MAX_PRICE
        ):
            flash(
                "El precio base debe ser mayor que cero y no superar "
                "9.999.999.999,99 en la moneda seleccionada.",
                "danger",
            )
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))
        if (
            not commission_percent.is_finite()
            or commission_percent < 0
            or commission_percent > 100
        ):
            flash("La comisión debe estar entre 0% y 100%.", "danger")
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))
        if quantity < 1 or quantity > 2147483647:
            flash("La cantidad debe ser un número entero positivo válido.", "danger")
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))

        duplicate_lots = Auction.query.filter(
            Auction.group_id == group.id,
            Auction.lot_number == lot_number,
            Auction.id != auction.id,
        )
        if group.id == auction.group_id and lot_number == auction.lot_number:
            duplicate_lots = duplicate_lots.filter(
                Auction.closes_at > datetime.now(timezone.utc).replace(tzinfo=None)
            )
        if duplicate_lots.first():
            flash("Ese número de lote ya existe dentro del grupo seleccionado.", "danger")
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))

        original_start_value = auction.starts_at_montevideo.strftime("%Y-%m-%dT%H:%M")
        submitted_start = request.form.get("starts_at", "")
        submitted_close_date = request.form.get("closes_on", "")
        try:
            starts_at = auction.starts_at
            if submitted_start != original_start_value:
                local_start = datetime.strptime(
                    submitted_start, "%Y-%m-%dT%H:%M"
                ).replace(tzinfo=URUGUAY_TZ)
                starts_at = local_start.astimezone(timezone.utc).replace(tzinfo=None)
            closes_at = (
                _local_datetime(request.form.get("closes_at", ""))
                if auction.is_in_person else _closing_datetime(submitted_close_date)
            )
        except ValueError:
            flash("Ingresá una fecha de inicio y una fecha de cierre válidas.", "danger")
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))
        duration = closes_at.replace(tzinfo=None) - starts_at.replace(tzinfo=None)
        if auction.is_in_person and duration <= timedelta(0):
            flash("La finalización debe ser posterior al inicio.", "danger")
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))
        if auction.is_in_person and duration > MAX_AUCTION_DURATION:
            flash("La duración no puede superar los 30 días.", "danger")
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))
        if not auction.is_in_person and (
            duration < timedelta(hours=1) or _exceeds_max_closing_date(starts_at, closes_at)
        ):
            flash("La duración debe estar entre 1 hora y 30 días.", "danger")
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))

    is_finished = auction.closes_at.replace(tzinfo=None) <= datetime.now(timezone.utc).replace(
        tzinfo=None
    )
    featured_on_home = (
        auction.featured_on_home
        if is_finished
        else request.form.get("featured_on_home") == "on"
    )
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if featured_on_home and closes_at.replace(tzinfo=None) <= now:
        flash("No se puede destacar una subasta finalizada.", "danger")
        return redirect(url_for("private_area.edit_auction", auction_id=auction.id))
    if featured_on_home and (
        not auction.featured_on_home or group.id != auction.group_id
    ):
        feature_limit_message = _feature_limit_message(group.name, now)
        if feature_limit_message:
            flash(feature_limit_message, "danger")
            return redirect(url_for("private_area.edit_auction", auction_id=auction.id))

    try:
        removed_photo_ids = list(
            dict.fromkeys(int(value) for value in request.form.getlist("remove_photo_ids"))
        )
    except ValueError:
        flash("La selección de fotos no es válida.", "danger")
        return redirect(url_for("private_area.edit_auction", auction_id=auction.id))
    photos_by_id = {photo.id: photo for photo in auction.photos}
    if any(photo_id not in photos_by_id for photo_id in removed_photo_ids):
        flash("La selección contiene fotos que no pertenecen a este lote.", "danger")
        return redirect(url_for("private_area.edit_auction", auction_id=auction.id))

    photos = _uploaded_photos()
    if photos is None:
        return redirect(url_for("private_area.edit_auction", auction_id=auction.id))

    auction.title = title
    auction.description = description
    auction.featured_on_home = featured_on_home
    if not has_history:
        auction.lot_number = lot_number
        auction.group_id = group.id
        auction.group_name = group.name
        auction.starting_price = (
            starting_price.quantize(Decimal("0.01")) if starting_price is not None else None
        )
        auction.current_price = auction.starting_price
        auction.currency = currency
        auction.commission_percent = commission_percent.quantize(Decimal("0.01"))
        auction.quantity = quantity
        auction.sale_mode = sale_mode
        if submitted_start != original_start_value:
            auction.starts_at = starts_at
        auction.closes_at = closes_at
    for photo_id in removed_photo_ids:
        db.session.delete(photos_by_id[photo_id])
    auction.photos.extend(photos)
    if not _commit_auction():
        return redirect(url_for("private_area.edit_auction", auction_id=auction_id))
    flash(f"El lote {auction.display_lot_number} se actualizó correctamente.", "success")
    return redirect(url_for("private_area.dashboard"))


@private_area_bp.post("/grupos")
@private_area_required
@csrf_protect
def create_group():
    name = request.form.get("name", "").strip()
    if not name or len(name) > 100:
        flash("Ingresá un nombre de grupo de hasta 100 caracteres.", "danger")
        return redirect(url_for("private_area.dashboard"))
    if AuctionGroup.query.filter(func.lower(AuctionGroup.name) == name.lower()).first():
        flash("Ya existe un grupo con ese nombre.", "warning")
        return redirect(url_for("private_area.dashboard"))

    db.session.add(AuctionGroup(name=name))
    db.session.commit()
    flash(f"Se creó el grupo «{name}». Ya podés agregarle lotes.", "success")
    return redirect(url_for("private_area.dashboard"))


def _lots_with_history(auction_ids: list[int]) -> list[Auction]:
    if not auction_ids:
        return []
    ids_with_bids = {
        row[0]
        for row in db.session.query(Bid.auction_id)
        .filter(Bid.auction_id.in_(auction_ids))
        .distinct()
        .all()
    }
    ids_with_payments = {
        row[0]
        for row in db.session.query(AuctionPayment.auction_id)
        .filter(AuctionPayment.auction_id.in_(auction_ids))
        .all()
    }
    blocked_ids = ids_with_bids | ids_with_payments
    return [auction for auction in Auction.query.filter(Auction.id.in_(blocked_ids)).all()]


def _delete_auctions(auctions: list[Auction]) -> None:
    auction_ids = [auction.id for auction in auctions]
    bid_ids = db.select(Bid.id).where(Bid.auction_id.in_(auction_ids))
    db.session.execute(
        db.delete(AuctionOutbidNotification).where(
            or_(AuctionOutbidNotification.outbid_bid_id.in_(bid_ids),
                AuctionOutbidNotification.replacement_bid_id.in_(bid_ids))
        )
    )
    for model in (AuctionPayment, AuctionFavorite, AuctionClosingReminder,
                  AuctionCompletionNotification):
        db.session.execute(db.delete(model).where(model.auction_id.in_(auction_ids)))
    for auction in auctions:
        db.session.delete(auction)


def _deletion_confirmation(auctions: list[Auction], group: AuctionGroup, *, whole_group: bool):
    history = _lots_with_history([auction.id for auction in auctions])
    confirmed_ids = set(request.form.getlist("confirmed_auction_ids"))
    current_ids = {str(auction.id) for auction in auctions}
    is_confirmed = request.form.get("confirm_delete") == "1"
    if (history and not is_confirmed) or (is_confirmed and confirmed_ids != current_ids):
        payments = {
            payment.auction_id: payment
            for payment in AuctionPayment.query.filter(
                AuctionPayment.auction_id.in_([auction.id for auction in auctions])
            ).all()
        }
        now = datetime.now(timezone.utc)
        unpaid = [auction for auction in history
                  if (auction.closes_at if auction.closes_at.tzinfo is not None
                      else auction.closes_at.replace(tzinfo=timezone.utc)) <= now
                  and auction.bid_count and
                  (auction.id not in payments or payments[auction.id].status != "paid")]
        return render_template(
            "private_delete_confirm.html", auctions=auctions, group=group,
            whole_group=whole_group, unpaid=unpaid,
            return_to_sales=not whole_group and request.form.get("return_to") == "sales",
        )
    return None


@private_area_bp.post("/grupos/<int:group_id>/eliminar")
@private_area_required
@csrf_protect
def delete_group(group_id: int):
    group = db.session.execute(
        db.select(AuctionGroup)
        .where(AuctionGroup.id == group_id)
        .with_for_update()
    ).scalar_one_or_none()
    if group is None:
        abort(404)
    auctions = (
        Auction.query.filter_by(group_id=group.id)
        .order_by(Auction.id.asc())
        .with_for_update()
        .all()
    )
    confirmation = _deletion_confirmation(auctions, group, whole_group=True)
    if confirmation is not None:
        return confirmation
    _delete_auctions(auctions)
    group_name = group.name
    db.session.delete(group)
    db.session.commit()
    flash(f"Se eliminó el grupo «{group_name}» y sus lotes.", "success")
    return redirect(url_for("private_area.dashboard"))


@private_area_bp.post("/grupos/<int:group_id>/lotes/republicar")
@private_area_required
@csrf_protect
def relaunch_group_auctions(group_id: int):
    group = db.session.get(AuctionGroup, group_id)
    if group is None:
        abort(404)

    raw_ids = request.form.getlist("auction_ids")
    try:
        auction_ids = list(dict.fromkeys(int(value) for value in raw_ids))
    except ValueError:
        flash("La selección de lotes no es válida.", "danger")
        return redirect(url_for("private_area.dashboard"))
    if not auction_ids or any(auction_id <= 0 for auction_id in auction_ids):
        flash("Seleccioná uno o más lotes para republicar.", "warning")
        return redirect(url_for("private_area.dashboard"))

    auctions = (
        Auction.query.filter(
            Auction.group_id == group.id,
            Auction.id.in_(auction_ids),
        )
        .order_by(Auction.id.asc())
        .with_for_update()
        .all()
    )
    if len(auctions) != len(auction_ids):
        flash("La selección contiene lotes que no pertenecen a este grupo.", "danger")
        return redirect(url_for("private_area.dashboard"))
    if len({auction.lot_identity_id or auction.id for auction in auctions}) != len(auctions):
        flash("Seleccioná solo una ronda de cada lote.", "warning")
        return redirect(url_for("private_area.dashboard"))

    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    for auction in auctions:
        if auction.is_in_person:
            flash("Los lotes de subasta en local no se pueden republicar online.", "danger")
            return redirect(url_for("private_area.dashboard"))
        if auction.is_active or auction.is_upcoming:
            flash("Solo se pueden republicar lotes que ya hayan finalizado.", "warning")
            return redirect(url_for("private_area.dashboard"))
        if auction.starting_price is None:
            flash("El lote seleccionado no tiene un precio base válido.", "danger")
            return redirect(url_for("private_area.dashboard"))

        with db.session.no_autoflush:
            duplicate = Auction.query.filter(
                Auction.group_id == group.id,
                or_(
                    Auction.lot_number == auction.lot_number,
                    Auction.id == (auction.lot_identity_id or auction.id),
                    Auction.lot_identity_id == (auction.lot_identity_id or auction.id),
                ),
                Auction.closes_at > now_utc,
            ).first()
        if duplicate is not None:
            flash(
                f"El lote {auction.display_lot_number} ya tiene una publicación activa o próxima.",
                "warning",
            )
            return redirect(url_for("private_area.dashboard"))

    stock = {auction.id: _relaunch_stock(auction) for auction in auctions}
    sold_out = [auction for auction in auctions if stock[auction.id][0] == 0]
    if sold_out:
        numbers = ", ".join(auction.display_lot_number for auction in sold_out)
        flash(f"Sin unidades para republicar (vendido completo): {numbers}.", "warning")
        auctions = [auction for auction in auctions if auction not in sold_out]
        if not auctions:
            return redirect(url_for("private_area.dashboard"))

    today = datetime.now(URUGUAY_TZ).date()
    closing_options = {
        (today + timedelta(days=days)).isoformat(): days
        for days in range(1, MAX_AUCTION_DURATION.days + 1)
    }
    if request.form.get("confirm") != "1":
        return render_template(
            "private_relaunch.html",
            group=group,
            auctions=auctions,
            stock=stock,
            closing_options=[
                (value, days, (today + timedelta(days=days)).strftime("%d/%m/%Y"))
                for value, days in closing_options.items()
            ],
            default_days=2,
        )
    closing_dates = {
        auction.id: request.form.get(f"closes_on_{auction.id}", "")
        for auction in auctions
    }
    if any(value not in closing_options for value in closing_dates.values()):
        flash("Elegí un plazo de 1 a 30 días para cada lote.", "danger")
        return redirect(url_for("private_area.dashboard"))

    quantities = {}
    for auction in auctions:
        limit, default, _note = stock[auction.id]
        raw = request.form.get(f"quantity_{auction.id}") or str(default or "")
        quantity = int(raw) if raw.isascii() and raw.isdigit() and len(raw) <= 10 else 0
        if not 1 <= quantity <= (auction.quantity if limit is None else limit):
            flash(
                f"Revisá la cantidad a republicar del lote {auction.display_lot_number}.",
                "danger",
            )
            return redirect(url_for("private_area.dashboard"))
        quantities[auction.id] = quantity

    new_photos = {}
    for auction in auctions:
        photos = _uploaded_photos(f"photos_{auction.id}")
        if photos is None:
            discard_uploaded_photos(
                [photo for uploaded in new_photos.values() for photo in uploaded]
            )
            return redirect(url_for("private_area.dashboard"))
        new_photos[auction.id] = photos

    relaunches = []
    for auction in auctions:
        copied_photos = [
            AuctionImage(
                filename=photo.filename,
                content_type=photo.content_type,
                data=photo.data,
                cloud_url=photo.cloud_url,
                cloud_public_id=photo.cloud_public_id,
            )
            for photo in auction.photos
        ]
        starting_price = auction.starting_price.quantize(Decimal("0.01"))
        relaunch = Auction(
            title=auction.title,
            description=auction.description,
            lot_number=auction.lot_number,
            group_name=group.name,
            sales_group=group,
            lot_identity_id=auction.lot_identity_id or auction.id,
            starting_price=starting_price,
            current_price=starting_price,
            currency=auction.currency,
            commission_percent=auction.commission_percent,
            quantity=quantities[auction.id],
            sale_mode=auction.sale_mode,
            featured_on_home=False,
            starts_at=now_utc,
            closes_at=_closing_datetime(closing_dates[auction.id]),
            photos=copied_photos + new_photos[auction.id],
        )
        db.session.add(relaunch)
        relaunches.append(relaunch)

    if not _commit_auction():
        return redirect(url_for("private_area.dashboard"))
    flash(
        f"Se republicaron {len(relaunches)} lote{'' if len(relaunches) == 1 else 's'} "
        f"dentro del grupo «{group.name}».",
        "success",
    )
    return redirect(url_for("private_area.dashboard"))


@private_area_bp.post("/grupos/<int:group_id>/lotes/eliminar")
@private_area_required
@csrf_protect
def delete_group_auctions(group_id: int):
    group = db.session.get(AuctionGroup, group_id)
    if group is None:
        abort(404)
    return_endpoint = (
        "private_area.sales" if request.form.get("return_to") == "sales"
        else "private_area.dashboard"
    )
    raw_ids = request.form.getlist("auction_ids")
    try:
        auction_ids = list(dict.fromkeys(int(value) for value in raw_ids))
    except ValueError:
        flash("La selección de lotes no es válida.", "danger")
        return redirect(url_for(return_endpoint))
    if not auction_ids or any(auction_id <= 0 for auction_id in auction_ids):
        flash("Seleccioná uno o más lotes para eliminar.", "warning")
        return redirect(url_for(return_endpoint))
    auctions = (
        Auction.query.filter(
            Auction.group_id == group.id,
            Auction.id.in_(auction_ids),
        )
        .order_by(Auction.id.asc())
        .with_for_update()
        .all()
    )
    if len(auctions) != len(auction_ids):
        flash("La selección contiene lotes que no pertenecen a este grupo.", "danger")
        return redirect(url_for(return_endpoint))
    confirmation = _deletion_confirmation(auctions, group, whole_group=False)
    if confirmation is not None:
        return confirmation
    _delete_auctions(auctions)
    db.session.commit()
    flash(f"Se eliminaron {len(auctions)} lote(s) del grupo «{group.name}».", "success")
    return redirect(url_for(return_endpoint))


@private_area_bp.post("/lotes/<int:auction_id>/portada")
@private_area_required
@csrf_protect
def update_home_feature(auction_id: int):
    auction = db.get_or_404(Auction, auction_id)
    featured_on_home = request.form.get("featured_on_home") == "on"
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if featured_on_home and auction.closes_at.replace(tzinfo=None) <= now:
        flash("No se puede destacar una subasta finalizada.", "danger")
        return redirect(url_for("private_area.dashboard"))
    if featured_on_home and not auction.featured_on_home:
        feature_limit_message = _feature_limit_message(auction.group_name, now)
        if feature_limit_message:
            flash(feature_limit_message, "danger")
            return redirect(url_for("private_area.dashboard"))
    auction.featured_on_home = featured_on_home
    db.session.commit()
    flash("Se actualizó la selección de portada.", "success")
    return redirect(url_for("private_area.dashboard"))


def _carousel_candidates() -> list:
    """Photos of active or upcoming lots: the only ones the home page can show."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return db.session.execute(
        db.select(
            AuctionImage.id,
            AuctionImage.cloud_url,
            AuctionImage.carousel_position,
            Auction,
        )
        .join(AuctionImage.auction)
        .where(Auction.closes_at > now)
        .order_by(Auction.group_name, Auction.id, AuctionImage.id)
    ).all()


@private_area_bp.get("/carrusel")
@private_area_required
def carousel():
    photos = _carousel_candidates()
    selected = sorted(
        (photo for photo in photos if photo.carousel_position is not None),
        key=lambda photo: photo.carousel_position,
    )
    return render_template(
        "private_carousel.html",
        photos=photos,
        selected_ids=[photo.id for photo in selected],
        carousel_size=CAROUSEL_SIZE,
    )


@private_area_bp.post("/carrusel")
@private_area_required
@csrf_protect
def save_carousel():
    available = {str(photo.id): photo.id for photo in _carousel_candidates()}
    chosen = request.form.getlist("photo_ids")
    if len(chosen) > CAROUSEL_SIZE:
        flash(f"El carrusel admite como máximo {CAROUSEL_SIZE} fotos.", "danger")
    elif len(set(chosen)) != len(chosen) or not set(chosen) <= available.keys():
        flash(
            "Alguna foto ya no está disponible. Revisá la selección y guardá de nuevo.",
            "danger",
        )
    else:
        db.session.execute(
            db.update(AuctionImage)
            .where(AuctionImage.carousel_position.is_not(None))
            .values(carousel_position=None)
        )
        for position, photo_id in enumerate(chosen, start=1):
            db.session.execute(
                db.update(AuctionImage)
                .where(AuctionImage.id == available[photo_id])
                .values(carousel_position=position)
            )
        db.session.commit()
        flash(
            "Se guardó el carrusel de fotos." if chosen
            else "La portada vuelve a mostrar el carrusel automático.",
            "success",
        )
    return redirect(url_for("private_area.carousel"))


@private_area_bp.get("/fotos/<int:photo_id>")
def photo(photo_id: int):
    cloud_url = db.session.execute(
        db.select(AuctionImage.cloud_url).where(AuctionImage.id == photo_id)
    ).scalar_one_or_none()
    if cloud_url is None:
        image = db.session.execute(
            db.select(
                AuctionImage.content_type,
                AuctionImage.filename,
                AuctionImage.data,
            ).where(AuctionImage.id == photo_id)
        ).one_or_none()
        if image is None:
            abort(404)
        content_type, filename, data = image
    else:
        response = redirect(cloud_url, code=302)
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response
    if data is None:
        current_app.logger.error("La foto %s no tiene contenido.", photo_id)
        abort(500)
    response = send_file(
        BytesIO(data),
        mimetype=content_type,
        download_name=filename,
        as_attachment=False,
        max_age=31536000,
    )
    response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return response
