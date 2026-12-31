from io import BytesIO, StringIO
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import csv
import json
import re
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo
from sqlalchemy import event
from sqlalchemy.orm.attributes import set_committed_value

from app import create_app
from app.auction_reminders import (
    send_due_auction_closing_reminders,
    send_due_auction_completion_notifications,
    send_due_auction_outbid_notifications,
    send_due_auction_reminders,
)
from app.database import db
from routes.auction import minimum_bid_increment
from models.auction import Auction
from models.auction_closing_reminder import AuctionClosingReminder
from models.auction_completion_notification import AuctionCompletionNotification
from models.auction_favorite import AuctionFavorite
from models.auction_group import AuctionGroup
from models.auction_image import AuctionImage
from models.auction_outbid_notification import AuctionOutbidNotification
from models.auction_payment import AuctionPayment
from models.auction_reminder import AuctionReminder
from models.bid import Bid
from models.user import User


class PrivateAreaConfig:
    TESTING = True
    SECRET_KEY = "test-key"
    PRIVATE_AREA_PASSWORD = "test-private-password"
    SMTP_HOST = "smtp.example.test"
    SMTP_PORT = 587
    SMTP_USERNAME = "sender@example.test"
    SMTP_PASSWORD = "test-smtp-password"
    SMTP_FROM_EMAIL = "Remate Martínez <sender@example.test>"
    PUBLIC_BASE_URL = "https://remate.example.test"
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    CLOUD_NAME_CLOUDINARY = "test-cloud"
    API_KEY_CLOUDINARY = "test-key"
    API_SECRET_CLOUDINARY = "test-secret"


class PrivateAreaTest(unittest.TestCase):
    def setUp(self):
        self.bid_notification_patcher = patch(
            "routes.auction.send_business_notification"
        )
        self.bid_notification = self.bid_notification_patcher.start()
        self.outbid_notification_patcher = patch(
            "routes.auction.send_due_auction_outbid_notifications", return_value=0
        )
        self.outbid_notification_patcher.start()
        self.purchase_notification_patcher = patch(
            "routes.account.send_business_notification"
        )
        self.purchase_notification = self.purchase_notification_patcher.start()
        self.addCleanup(self.bid_notification_patcher.stop)
        self.addCleanup(self.outbid_notification_patcher.stop)
        self.addCleanup(self.purchase_notification_patcher.stop)
        self.photo_upload_patcher = patch(
            "routes.private_area.upload_photo",
            return_value=(
                "https://res.cloudinary.com/test-cloud/image/upload/v1/remate/photo.png",
                "remate/photo",
            ),
        )
        self.photo_upload = self.photo_upload_patcher.start()
        self.addCleanup(self.photo_upload_patcher.stop)
        self.app = create_app(PrivateAreaConfig)
        self.client = self.app.test_client()
        with self.app.app_context():
            db.drop_all()
            db.create_all()
        self.created_groups = {}
        self.client.get("/area-privada")

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()

    def csrf_token(self):
        with self.client.session_transaction() as session:
            return session["csrf_token"]

    def login(self):
        return self.client.post(
            "/area-privada",
            data={
                "csrf_token": self.csrf_token(),
                "password": "test-private-password",
            },
        )

    def login_user(self, username="member"):
        with self.app.app_context():
            user = User(
                username=username,
                full_name="Test Member",
                email=f"{username}@example.test",
                phone="099123456",
                shipping_address="18 de Julio 1000",
                city="Montevideo",
                postal_code="11100",
            )
            user.set_password("safe-password")
            db.session.add(user)
            db.session.commit()
            user_id = user.id
        with self.client.session_transaction() as session:
            session["user_id"] = user_id
        return user_id

    def test_payment_page_handles_aware_and_naive_closing_dates(self):
        self.login()
        self.create_lot("PAY-TZ")
        winner_id = self.login_user("winner-tz")
        with self.app.app_context():
            auction = Auction.query.one()
            auction_id = auction.id
            auction.closes_at = datetime.now(timezone.utc) - timedelta(minutes=5)
            auction.current_price = 150
            db.session.add(Bid(amount=150, auction=auction, user_id=winner_id))
            db.session.commit()

        # SQLite removes tzinfo; reproduce the aware values returned by PostgreSQL.
        for aware in (False, True):
            for closed in (True, False):
                with self.subTest(aware=aware, closed=closed):
                    close_time = datetime.now(timezone.utc) + timedelta(
                        minutes=-5 if closed else 5
                    )
                    if aware:
                        close_time = close_time.astimezone(timezone(timedelta(hours=3)))
                    else:
                        close_time = close_time.replace(tzinfo=None)

                    def load_auction(model, identifier):
                        auction = db.session.get(model, identifier)
                        auction.closes_at = close_time
                        return auction

                    with patch.object(db, "get_or_404", side_effect=load_auction):
                        response = self.client.get(f"/cuenta/subasta/{auction_id}/pagar?units=1")
                    self.assertEqual(response.status_code, 200 if closed else 404)
                    if closed:
                        page = response.get_data(as_text=True)
                        self.assertIn("Transferencia bancaria BROU", page)
                        self.assertIn("Cuenta Prex", page)
                        self.assertIn("001901236", page)
                        self.assertIn("1224579", page)

    def test_navigation_links_follow_requested_order(self):
        response = self.client.get("/")
        page = response.get_data(as_text=True)
        self.assertIn("Funcionamiento del remate", page)
        self.assertIn("20% de comisión", page)
        self.assertIn("Incrementos de las pujas", page)
        self.assertIn("Hasta $U 500: de $U 50 en $U 50", page)
        self.assertIn("Más de $U 500 y hasta $U 2.000: de $U 100 en $U 100", page)
        self.assertIn("Más de $U 2.000 y hasta $U 10.000: de $U 500 en $U 500", page)
        self.assertIn("Más de $U 10.000: de $U 1.000 en $U 1.000", page)
        self.assertIn(
            "cada nueva puja aumenta exactamente US$ 50, cualquiera que sea el precio",
            page,
        )
        self.assertIn("Av. 8 de Octubre 4336/4328", page)
        labels = (
            "Inicio",
            "Ingresar",
            "Crear cuenta",
            "Subastas activas",
            "Próximas subastas",
            "Cómo funciona",
            "Contacto",
            "Área privada",
        )
        positions = [page.index(label) for label in labels]
        self.assertEqual(positions, sorted(positions))
        self.assertIn('href="/proximas-subastas"', page)

    def test_home_hero_slider_links_to_multiple_auction_details(self):
        self.login()
        self.create_lot("SLIDE-01")
        self.create_lot("SLIDE-02")
        with self.app.app_context():
            auctions = Auction.query.order_by(Auction.id.asc()).all()
            auctions[0].image_url = "https://example.test/slide-01.jpg"
            auctions[1].image_url = "https://example.test/slide-02.jpg"
            auction_ids = [auction.id for auction in auctions]
            db.session.commit()

        page = self.client.get("/").get_data(as_text=True)

        self.assertIn('data-hero-slider', page)
        self.assertIn('data-hero-dot="0"', page)
        self.assertIn('data-hero-dot="1"', page)
        for auction_id in auction_ids:
            self.assertIn(f'href="/subasta/{auction_id}"', page)
        self.assertIn("home-slider.js", page)

    def test_chosen_carousel_photos_keep_order_and_hide_finished_lots(self):
        self.login()
        self.create_lot("CAR-01")
        self.create_lot("CAR-02")
        with self.app.app_context():
            first, second = Auction.query.order_by(Auction.id.asc()).all()
            for auction, name in ((first, "a"), (first, "b"), (second, "c")):
                auction.photos.append(AuctionImage(
                    filename=f"{name}.png", content_type="image/png",
                    cloud_url=f"https://example.test/{name}.png",
                ))
            db.session.commit()
            ids = {
                photo.filename[0]: str(photo.id)
                for photo in AuctionImage.query.filter(
                    AuctionImage.cloud_url.like("https://example.test/%")
                )
            }
            first_id = first.id

        def save(photo_ids):
            return self.client.post("/area-privada/carrusel", data={
                "csrf_token": self.csrf_token(), "photo_ids": photo_ids,
            }, follow_redirects=True)

        def slides():
            page = self.client.get("/").get_data(as_text=True)
            return re.findall(r'class="hero-photo" src="([^"]+)"', page)

        save([ids["c"], ids["a"], ids["b"]])
        expected = [f"https://example.test/{name}.png" for name in "cab"]
        self.assertEqual(slides(), expected)

        for invalid in ([ids["a"], ids["a"]], ["999999"], [ids["a"]] * 9):
            save(invalid)
            self.assertEqual(slides(), expected)

        with self.app.app_context():
            db.session.get(Auction, first_id).closes_at = (
                datetime.now(timezone.utc) - timedelta(minutes=1)
            )
            db.session.commit()
        self.assertEqual(slides(), ["https://example.test/c.png"])
        picker = self.client.get("/area-privada/carrusel").get_data(as_text=True)
        self.assertNotIn("https://example.test/a.png", picker)

        save([])
        with self.app.app_context():
            self.assertEqual(
                AuctionImage.query.filter(AuctionImage.carousel_position.isnot(None)).count(),
                0,
            )

    def test_active_page_aggregates_bid_counts_in_one_query(self):
        self.login()
        for index in range(3):
            self.create_lot(f"COUNT-{index}")

        statements = []

        def capture_statement(connection, cursor, statement, parameters, context, executemany):
            if "count(bid.id)" in statement.lower():
                statements.append(statement)

        with self.app.app_context():
            event.listen(db.engine, "before_cursor_execute", capture_statement)
            try:
                response = self.client.get("/subastas-activas")
            finally:
                event.remove(db.engine, "before_cursor_execute", capture_statement)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(statements), 1)
        self.assertIn("GROUP BY", statements[0].upper())

    def create_lot(self, lot_number, *, featured=False, photos=None, **overrides):
        group_name = overrides.pop("group_name", "Colección")
        if group_name not in self.created_groups:
            self.client.post(
                "/area-privada/grupos",
                data={"csrf_token": self.csrf_token(), "name": group_name},
            )
            with self.app.app_context():
                self.created_groups[group_name] = AuctionGroup.query.filter_by(
                    name=group_name
                ).one().id
        data = {
            "csrf_token": self.csrf_token(),
            "title": f"Artículo {lot_number}",
            "description": "Descripción del artículo",
            "lot_number": lot_number,
            "group_id": str(self.created_groups[group_name]),
            "starting_price": "100.00",
            "commission_percent": "20",
            "quantity": "3",
            "sale_mode": "units",
            "start_mode": "now",
        }
        data.update(overrides)
        if data.get("start_mode") == "scheduled" and "starts_at" not in data:
            start = (datetime.now(timezone.utc) + timedelta(hours=25)).astimezone(
                ZoneInfo("America/Montevideo")
            )
            data["starts_at"] = start.strftime("%Y-%m-%dT%H:%M")
        if "closes_on" not in data:
            start = (
                datetime.strptime(data["starts_at"], "%Y-%m-%dT%H:%M")
                .replace(tzinfo=ZoneInfo("America/Montevideo"))
                if data.get("start_mode") == "scheduled"
                else datetime.now(timezone.utc).astimezone(
                    ZoneInfo("America/Montevideo")
                )
            )
            data["closes_on"] = (start.date() + timedelta(days=2)).isoformat()
        if featured:
            data["featured_on_home"] = "on"
        if photos:
            data["photos"] = photos
        return self.client.post(
            "/area-privada/lotes",
            data=data,
            content_type="multipart/form-data",
            follow_redirects=True,
        )

    def test_private_panel_requires_password_and_rejects_wrong_password(self):
        response = self.client.get("/area-privada/panel")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.get("/area-privada/historial-pujas").status_code, 302)
        self.assertEqual(self.client.get("/area-privada/ventas").status_code, 302)
        self.assertEqual(
            self.client.post("/area-privada/ventas/enviar-correo-prueba").status_code,
            302,
        )
        self.assertEqual(self.client.get("/area-privada/clientes").status_code, 302)

        response = self.client.post(
            "/area-privada",
            data={"csrf_token": self.csrf_token(), "password": "incorrecta"},
            follow_redirects=True,
        )
        self.assertIn("no es correcta", response.get_data(as_text=True))

        response = self.login()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.get("/area-privada/panel").status_code, 200)

    def test_in_person_lot_creation_edit_publication_and_bid_rejection(self):
        self.login()
        local_now = datetime.now(ZoneInfo("America/Montevideo"))
        start = (local_now + timedelta(days=1)).replace(second=0, microsecond=0)
        end = start + timedelta(hours=2)
        response = self.create_lot(
            "LOCAL-01", is_in_person="on", starting_price="",
            starts_at=start.strftime("%Y-%m-%dT%H:%M"),
            closes_at=end.strftime("%Y-%m-%dT%H:%M"),
        )
        self.assertIn("se publicó correctamente", response.get_data(as_text=True))
        with self.app.app_context():
            auction = Auction.query.one()
            auction_id = auction.id
            group_id = auction.group_id
            self.assertTrue(auction.is_in_person)
            self.assertIsNone(auction.starting_price)
            self.assertIsNone(auction.current_price)
            self.assertEqual(auction.starts_at_montevideo, start)
            self.assertEqual(auction.closes_at_montevideo, end)

        page = self.client.get("/proximas-subastas").get_data(as_text=True)
        self.assertIn("Sin ofertas online", page)
        self.assertNotIn("PRECIO BASE / UNIDAD", page)
        detail = self.client.get(f"/subasta/{auction_id}").get_data(as_text=True)
        self.assertIn("exclusivamente en el local", detail)
        self.assertNotIn("Precio inicial", detail)
        from routes.help import _answer
        with self.app.test_request_context():
            self.assertIn("exclusivamente en el local", _answer("LOCAL-01")[0])

        edited_end = end + timedelta(hours=1)
        edit = self.client.post(
            f"/area-privada/lotes/{auction_id}/editar",
            data={
                "csrf_token": self.csrf_token(), "title": "Artículo actualizado",
                "description": "Descripción", "lot_number": "LOCAL-01",
                "group_id": str(group_id), "sale_mode": "units", "quantity": "3",
                "commission_percent": "20", "starts_at": start.strftime("%Y-%m-%dT%H:%M"),
                "closes_at": edited_end.strftime("%Y-%m-%dT%H:%M"),
            },
            follow_redirects=True,
        )
        self.assertIn("se actualizó correctamente", edit.get_data(as_text=True))
        with self.app.app_context():
            auction = db.session.get(Auction, auction_id)
            self.assertIsNone(auction.starting_price)
            self.assertEqual(auction.closes_at_montevideo, edited_end)
            auction.starts_at = datetime.now(timezone.utc) - timedelta(minutes=5)
            auction.closes_at = datetime.now(timezone.utc) + timedelta(hours=1)
            db.session.commit()
        active = self.client.get("/subastas-activas").get_data(as_text=True)
        self.assertIn("Artículo actualizado", active)
        self.assertIn("Sin ofertas online", active)
        self.assertNotIn(">⚒ <span>Ofertar</span>", active)
        self.login_user()
        bid = self.client.post(
            f"/subasta/{auction_id}/ofertar",
            data={"csrf_token": self.csrf_token(), "amount": "100"},
            follow_redirects=True,
        )
        self.assertIn("sin ofertas online", bid.get_data(as_text=True))
        self.assertNotIn("Hacer una oferta", bid.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(Bid.query.count(), 0)
            auction = db.session.get(Auction, auction_id)
            auction.closes_at = datetime.now(timezone.utc) - timedelta(minutes=1)
            db.session.commit()
            self.assertEqual(send_due_auction_completion_notifications(), {"email": 0, "telegram": 0})
        self.assertNotIn("Artículo actualizado", self.client.get("/subastas-activas").get_data(as_text=True))

    def test_in_person_lot_rejects_invalid_dates(self):
        self.login()
        start = (datetime.now(ZoneInfo("America/Montevideo")) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
        for starts_at, end in (("invalid", start), (start, ""), (start, start),
                               ("2000-01-01T10:00", start)):
            response = self.create_lot(
                "INVALID-LOCAL", is_in_person="on", starting_price="",
                starts_at=starts_at, closes_at=end, closes_on="2099-01-01",
            )
            self.assertNotIn("se publicó correctamente", response.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(Auction.query.count(), 0)

    def test_private_customer_and_bid_history_show_client_details(self):
        self.login()
        self.create_lot("PRIVATE-PII-01")
        bidder_id = self.login_user()
        with self.app.app_context():
            auction = Auction.query.one()
            auction_id = auction.id
            db.session.add(
                Bid(amount=Decimal("125.50"), auction=auction, user_id=bidder_id)
            )
            db.session.commit()

        self.login()
        bid_history = self.client.get("/area-privada/historial-pujas")
        self.assertEqual(bid_history.status_code, 200)
        bid_page = bid_history.get_data(as_text=True)
        for value in (
            "PRIVATE-PII-01",
            "$U 125.50",
            "Test Member",
            "member@example.test",
            "099123456",
            "18 de Julio 1000",
            "Montevideo",
            "11100",
        ):
            self.assertIn(value, bid_page)
        self.assertIn(f"/subasta/{auction_id}", bid_page)

        customers = self.client.get("/area-privada/clientes")
        self.assertEqual(customers.status_code, 200)
        customer_page = customers.get_data(as_text=True)
        self.assertIn("Clientes registrados", customer_page)
        self.assertIn("member@example.test", customer_page)
        self.assertIn("Test Member", customer_page)
        self.assertIn("Código postal", customer_page)

    def test_export_sales_individually_and_in_bulk(self):
        self.login()
        self.create_lot("PRINT-ONE")
        self.create_lot("PRINT-TWO", sale_mode="lot")
        self.create_lot("NOT-SOLD")
        winner_id = self.login_user("export-winner")
        with self.app.app_context():
            auctions = {auction.lot_number: auction for auction in Auction.query.all()}
            first, second, active = (auctions["PRINT-ONE"], auctions["PRINT-TWO"], auctions["NOT-SOLD"])
            first.title = "=1+1"
            first.closes_at = second.closes_at = datetime.now(timezone.utc) - timedelta(minutes=5)
            ids = [first.id, second.id]
            active_id = active.id
            db.session.add_all([
                Bid(amount=100, auction=first, user_id=winner_id),
                Bid(amount=150, auction=first, user_id=winner_id),
                Bid(amount=200, auction=second, user_id=winner_id),
                Bid(amount=300, auction=active, user_id=winner_id),
                AuctionPayment(auction=second, user_id=winner_id, method="prex", amount=240, status="paid"),
                AuctionPayment(auction=first, user_id=winner_id, method="prex", amount=360, units=2, status="pending"),
            ])
            db.session.commit()
        path = "/area-privada/ventas/exportar"
        page = self.client.get("/area-privada/ventas").get_data(as_text=True)
        self.assertIn("Imprimir seleccionados", page)
        self.assertIn("Descargar seleccionados (CSV)", page)
        self.assertIn('aria-label="Seleccionar todas las ventas"', page)
        for auction_id in ids:
            self.assertIn(f'value="{auction_id}" form="export-sales"', page)
        for selected_ids in ([ids[0]], ids):
            response = self.client.post(path, data={"csrf_token": self.csrf_token(),
                "auction_ids": [str(value) for value in selected_ids], "action": "print"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            content = response.get_data(as_text=True)
            self.assertIn("PRINT-ONE", content)
            self.assertEqual("PRINT-TWO" in content, len(selected_ids) == 2)
            self.assertNotIn("NOT-SOLD", content)
            self.assertIn("$U 360.00", content)
            self.assertIn("Test Member", content)
            self.assertIn("Pendiente", content)
            self.assertIn("guardar como PDF", content)
            if len(selected_ids) == 2:
                self.assertIn("$U 240.00", content)
                self.assertIn("Pagado", content)

        response = self.client.post(path, data={"csrf_token": self.csrf_token(),
            "auction_ids": [str(value) for value in ids], "action": "download"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment;", response.headers["Content-Disposition"])
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertTrue(response.data.startswith(b"\xef\xbb\xbf"))
        rows = list(csv.DictReader(StringIO(response.data.decode("utf-8-sig")), delimiter=";"))
        self.assertEqual(len(rows), 2)
        rows_by_lot = {row["Lote"]: row for row in rows}
        self.assertEqual(rows_by_lot["PRINT-ONE"]["Artículo"], "'=1+1")
        self.assertEqual(rows_by_lot["PRINT-ONE"]["Oferta ganadora"], "150.00")
        self.assertEqual(rows_by_lot["PRINT-ONE"]["Moneda"], "UYU")
        self.assertEqual(rows_by_lot["PRINT-ONE"]["Total con comisión"], "360.00")
        self.assertEqual(rows_by_lot["PRINT-ONE"]["Unidades adjudicadas"], "2")
        self.assertEqual(rows_by_lot["PRINT-TWO"]["Total con comisión"], "240.00")
        self.assertEqual(rows_by_lot["PRINT-TWO"]["Pago"], "Pagado")
        self.assertEqual(rows_by_lot["PRINT-ONE"]["Pago"], "Pendiente")
        single = self.client.post(path, data={"csrf_token": self.csrf_token(),
            "auction_ids": str(ids[1]), "action": "download"})
        self.assertNotIn("PRINT-ONE", single.data.decode("utf-8-sig"))
        self.assertIn("PRINT-TWO", single.data.decode("utf-8-sig"))

        for invalid_ids in ([], ["abc"], ["-1"], [str(active_id)], [str(ids[0]), str(active_id)], ["99999"]):
            response = self.client.post(path, data={"csrf_token": self.csrf_token(),
                "auction_ids": invalid_ids, "action": "download"})
            self.assertEqual(response.status_code, 302)
            self.assertNotIn("attachment", response.headers.get("Content-Disposition", ""))
        self.assertEqual(self.client.post(path, data={"auction_ids": str(ids[0]), "action": "download"}).status_code, 400)
        self.assertEqual(self.client.post(path, data={"csrf_token": self.csrf_token(),
            "auction_ids": str(ids[0]), "action": "invalid"}).status_code, 400)
        with self.client.session_transaction() as session:
            session.pop("private_area_authenticated")
        self.assertEqual(self.client.post(path, data={"csrf_token": self.csrf_token(),
            "auction_ids": str(ids[0]), "action": "download"}).status_code, 302)

    def test_sales_deletion_confirms_and_returns_to_sales(self):
        self.login()
        self.create_lot("SALE-UNPAID")
        self.create_lot("SALE-PAID")
        winner_id = self.login_user("sales-delete-winner")
        group_id = self.created_groups["Colección"]
        with self.app.app_context():
            auctions = {auction.lot_number: auction for auction in Auction.query.all()}
            unpaid, paid = auctions["SALE-UNPAID"], auctions["SALE-PAID"]
            unpaid_id, paid_id = unpaid.id, paid.id
            unpaid.closes_at = paid.closes_at = datetime.now(timezone.utc) - timedelta(minutes=5)
            db.session.add_all([
                Bid(amount=150, auction=unpaid, user_id=winner_id),
                Bid(amount=200, auction=paid, user_id=winner_id),
                AuctionPayment(auction=paid, user_id=winner_id, method="prex",
                               amount=720, status="paid"),
            ])
            db.session.commit()

        page = self.client.get("/area-privada/ventas").get_data(as_text=True)
        for label in ("Avisos de puja superada", "Reintentar avisos pendientes",
                      "Vista previa del correo", "Enviar correo de prueba"):
            self.assertNotIn(label, page)
        self.assertIn(f'action="/area-privada/grupos/{group_id}/lotes/eliminar"', page)
        self.assertIn('aria-label="Eliminar lote SALE-UNPAID"', page)
        self.assertIn('aria-label="Eliminar lote SALE-PAID"', page)
        path = f"/area-privada/grupos/{group_id}/lotes/eliminar"
        self.assertEqual(self.client.post(path, data={"auction_ids": unpaid_id,
            "return_to": "sales"}).status_code, 400)

        for auction_id, is_unpaid in ((unpaid_id, True), (paid_id, False)):
            data = {"csrf_token": self.csrf_token(), "auction_ids": str(auction_id),
                    "return_to": "sales"}
            response = self.client.post(path, data=data)
            self.assertEqual(response.status_code, 200)
            confirmation = response.get_data(as_text=True)
            self.assertEqual("Este lote aún no se ha pagado" in confirmation, is_unpaid)
            self.assertIn('href="/area-privada/ventas">Cancelar</a>', confirmation)
            self.assertIn('name="return_to" value="sales"', confirmation)
            self.assertIn("incluidos pujas, pagos y avisos", confirmation)
            with self.app.app_context():
                self.assertIsNotNone(db.session.get(Auction, auction_id))
            response = self.client.post(path, data={**data, "confirm_delete": "1",
                "confirmed_auction_ids": str(auction_id)})
            self.assertEqual(response.status_code, 302)
            self.assertTrue(response.headers["Location"].endswith("/area-privada/ventas"))
            with self.app.app_context():
                self.assertIsNone(db.session.get(Auction, auction_id))
                self.assertEqual(Bid.query.filter_by(auction_id=auction_id).count(), 0)
                self.assertEqual(AuctionPayment.query.filter_by(auction_id=auction_id).count(), 0)

        response = self.client.post(path, data={"csrf_token": self.csrf_token(),
            "auction_ids": "invalid", "return_to": "https://example.test/"})
        self.assertTrue(response.headers["Location"].endswith("/area-privada/panel"))

    def test_private_sales_list_closed_auctions_with_winning_bids(self):
        self.login()
        self.create_lot("SOLD-01")
        self.create_lot("ACTIVE-01")
        self.create_lot("NO-BIDS-01")
        bidder_id = self.login_user()
        with self.app.app_context():
            auctions = {
                auction.lot_number: auction
                for auction in Auction.query.all()
            }
            other_bidder = User(
                username="saleschallenger",
                full_name="Sales Challenger",
                email="challenger@example.test",
                phone="099987654",
                shipping_address="18 de Julio 1000",
                city="Montevideo",
                postal_code="11100",
            )
            other_bidder.set_password("safe-password")
            db.session.add(other_bidder)
            db.session.flush()
            auctions["SOLD-01"].closes_at = datetime.now(timezone.utc) - timedelta(
                hours=1
            )
            auctions["ACTIVE-01"].current_price = Decimal("200")
            db.session.add_all(
                [
                    Bid(
                        amount=Decimal("150"),
                        auction=auctions["SOLD-01"],
                        user_id=bidder_id,
                    ),
                    Bid(
                        amount=Decimal("200"),
                        auction=auctions["SOLD-01"],
                        user_id=other_bidder.id,
                    ),
                    Bid(
                        amount=Decimal("150"),
                        auction=auctions["ACTIVE-01"],
                        user_id=bidder_id,
                    ),
                ]
            )
            db.session.commit()

        page = self.client.get("/area-privada/ventas")
        self.assertEqual(page.status_code, 200)
        content = page.get_data(as_text=True)
        self.assertIn("Ventas realizadas", content)
        self.assertIn("SOLD-01", content)
        self.assertIn("Sales Challenger", content)
        self.assertIn("challenger@example.test", content)
        self.assertIn("$U 200.00", content)
        self.assertNotIn("ACTIVE-01", content)
        self.assertNotIn("NO-BIDS-01", content)

    @patch("routes.private_area.smtplib.SMTP")
    def test_private_area_can_send_winner_email_preview(self, smtp):
        self.login()
        mail_server = smtp.return_value.__enter__.return_value

        response = self.client.post(
            "/area-privada/ventas/enviar-correo-prueba",
            data={"csrf_token": self.csrf_token()},
            follow_redirects=True,
        )

        self.assertIn("Correo de prueba enviado a inforemateonline@gmail.com", response.get_data(as_text=True))
        smtp.assert_called_once_with("smtp.example.test", 587, timeout=30)
        mail_server.starttls.assert_called_once()
        mail_server.login.assert_called_once_with(
            "sender@example.test", "test-smtp-password"
        )
        message = mail_server.send_message.call_args.args[0]
        self.assertEqual(message["To"], "inforemateonline@gmail.com")
        self.assertIn("Ganaste la subasta", message["Subject"])
        plain_body = message.get_body(preferencelist=("plain",)).get_content()
        self.assertIn("No se creó una subasta", plain_body)
        html_body = message.get_body(preferencelist=("html",)).get_content()
        self.assertIn("¡Ganaste la subasta!", html_body)
        self.assertIn("DEMO-001", html_body)
        self.assertIn("$U 1,800.00", html_body)

    @patch("routes.private_area.send_due_auction_outbid_notifications", return_value=4)
    def test_outbid_retry_requires_private_session_and_csrf(self, retry):
        response = self.client.post("/area-privada/ventas/reintentar-avisos", data={"csrf_token": self.csrf_token()})
        self.assertEqual(response.status_code, 302)
        retry.assert_not_called()
        self.login()
        response = self.client.post("/area-privada/ventas/reintentar-avisos", data={})
        self.assertEqual(response.status_code, 400)
        retry.assert_not_called()
        response = self.client.post(
            "/area-privada/ventas/reintentar-avisos",
            data={"csrf_token": self.csrf_token()}, follow_redirects=True,
        )
        self.assertIn("Avisos de puja superada enviados: 4", response.get_data(as_text=True))
        retry.assert_called_once_with()

    @patch("routes.private_area.smtplib.SMTP")
    def test_private_area_test_email_accepts_requested_recipient(self, smtp):
        self.login()
        response = self.client.post(
            "/area-privada/ventas/enviar-correo-prueba",
            data={"csrf_token": self.csrf_token(), "recipient": "recipient@example.test"},
            follow_redirects=True,
        )
        self.assertIn("Correo de prueba enviado a recipient@example.test", response.get_data(as_text=True))
        message = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
        self.assertEqual(message["To"], "recipient@example.test")

    @patch("routes.private_area.smtplib.SMTP_SSL")
    def test_private_area_can_test_gmail_direct_tls(self, smtp):
        self.login()
        self.app.config["SMTP_HOST"] = "smtp.gmail.com"
        response = self.client.post(
            "/area-privada/ventas/enviar-correo-prueba",
            data={"csrf_token": self.csrf_token(), "recipient": "recipient@example.test", "direct_tls": "1"},
            follow_redirects=True,
        )
        self.assertIn("Correo de prueba enviado", response.get_data(as_text=True))
        self.assertEqual(smtp.call_args.args, ("smtp.gmail.com", 465))
        server = smtp.return_value.__enter__.return_value
        server.starttls.assert_not_called()
        server.login.assert_called_once()
        server.send_message.assert_called_once()

    @patch("routes.private_area.smtplib.SMTP")
    def test_private_area_test_email_rejects_multiple_recipients(self, smtp):
        self.login()
        response = self.client.post(
            "/area-privada/ventas/enviar-correo-prueba",
            data={"csrf_token": self.csrf_token(), "recipient": "a@example.test,b@example.test"},
            follow_redirects=True,
        )
        self.assertIn("Ingresá una dirección de correo válida", response.get_data(as_text=True))
        smtp.assert_not_called()

    def test_creates_grouped_unit_lot_with_persistent_photo(self):
        self.login()
        response = self.create_lot(
            "U-01",
            featured=True,
            photos=[
                (BytesIO(b"\x89PNG\r\n\x1a\nimage"), f"foto-{index}.png")
                for index in range(6)
            ],
        )
        self.assertIn("se publicó correctamente", response.get_data(as_text=True))

        with self.app.app_context():
            auction = Auction.query.one()
            image = AuctionImage.query.order_by(AuctionImage.id).first()
            auction_id = auction.id
            image_id = image.id
            self.assertEqual(auction.sale_mode, "units")
            self.assertEqual(auction.quantity, 3)
            self.assertEqual(str(auction.commission_percent), "20.00")
            self.assertEqual(len(auction.photos), 6)
            self.assertEqual(image.content_type, "image/png")

        home = self.client.get("/")
        self.assertIn(b"Art\xc3\xadculo U-01", home.data)
        self.assertIn(b"3 unidades", home.data)
        self.assertIn(
            b"https://res.cloudinary.com/test-cloud/image/upload/v1/remate/photo.png",
            home.data,
        )
        active = self.client.get("/subastas-activas")
        self.assertIn(b"Colecci\xc3\xb3n", active.data)
        detail = self.client.get(f"/subasta/{auction_id}")
        self.assertIn("Se vende por unidad.".encode(), detail.data)
        self.assertIn("al cierre elegís cuántas llevás (de 1 a 3)".encode(), detail.data)
        self.assertNotIn(b"se adjudica toda la cantidad", detail.data)
        self.assertIn(b'data-photo-lightbox aria-label="Vista ampliada', detail.data)
        self.assertEqual(detail.data.count(b'data-lightbox-image='), 6)
        self.assertIn(b'data-lightbox-previous', detail.data)
        self.assertIn(b'data-lightbox-next', detail.data)
        self.assertIn(b'photo-lightbox.js', detail.data)
        image_response = self.client.get(f"/area-privada/fotos/{image_id}")
        self.assertEqual(image_response.status_code, 302)
        self.assertEqual(
            image_response.headers["Cache-Control"],
            "public, max-age=31536000, immutable",
        )
        self.assertEqual(
            image_response.location,
            "https://res.cloudinary.com/test-cloud/image/upload/v1/remate/photo.png",
        )
        with self.app.app_context():
            self.assertIsNone(db.session.get(AuctionImage, image_id).data)

    def test_failed_photo_upload_does_not_create_lot(self):
        self.login()
        self.photo_upload.side_effect = ValueError("Cloudinary unavailable")
        response = self.create_lot(
            "FAIL-01", photos=[(BytesIO(b"\x89PNG\r\n\x1a\nimage"), "foto.png")]
        )
        self.assertIn("No se pudieron subir las fotos", response.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(Auction.query.count(), 0)

    def test_partial_upload_failure_cleans_previously_uploaded_photos(self):
        self.login()
        self.photo_upload.side_effect = [
            ("https://res.cloudinary.com/test-cloud/image/upload/v1/first.png", "remate/first"),
            ValueError("Cloudinary unavailable"),
        ]
        with patch("routes.private_area.discard_uploaded_photos") as discard:
            response = self.create_lot("FAIL-02", photos=[
                (BytesIO(b"\x89PNG\r\n\x1a\nfirst"), "first.png"),
                (BytesIO(b"\x89PNG\r\n\x1a\nsecond"), "second.png"),
            ])
        self.assertIn("No se pudieron subir las fotos", response.get_data(as_text=True))
        self.assertEqual(discard.call_args.args[0][0].cloud_public_id, "remate/first")
        with self.app.app_context():
            self.assertEqual(Auction.query.count(), 0)

    def test_cloudinary_upload_uses_configured_credentials_and_validates_response(self):
        from app.photo_storage import upload_photo

        with self.app.app_context(), patch("app.photo_storage.cloudinary.uploader.upload") as upload:
            upload.return_value = {
                "public_id": "remate/test",
                "secure_url": "https://res.cloudinary.com/test-cloud/image/upload/v1/remate/test.png",
            }
            url, public_id = upload_photo(b"image", "remate/test")
            self.assertEqual(public_id, "remate/test")
            self.assertEqual(url, upload.return_value["secure_url"])
            self.assertEqual(upload.call_args.kwargs["cloud_name"], "test-cloud")
            self.assertEqual(upload.call_args.kwargs["api_key"], "test-key")
            self.assertEqual(upload.call_args.kwargs["api_secret"], "test-secret")
            upload.return_value["secure_url"] = "https://example.test/photo.png"
            with self.assertRaises(ValueError):
                upload_photo(b"image", "remate/test")

    def test_legacy_photo_remains_available_before_migration(self):
        self.login()
        self.create_lot("LEGACY-01")
        with self.app.app_context():
            image = AuctionImage(
                auction=Auction.query.one(), filename="old.png",
                content_type="image/png", data=b"legacy-image"
            )
            db.session.add(image)
            db.session.commit()
            image_id = image.id
        response = self.client.get(f"/area-privada/fotos/{image_id}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, b"legacy-image")
        self.assertEqual(
            response.headers["Cache-Control"],
            "public, max-age=31536000, immutable",
        )

    def test_migration_verifies_image_before_removing_database_bytes(self):
        self.login()
        self.create_lot("MIG-01")
        data = b"\x89PNG\r\n\x1a\noriginal"
        with self.app.app_context():
            auction = Auction.query.one()
            image = AuctionImage(
                auction=auction, filename="old.png", content_type="image/png", data=data
            )
            db.session.add(image)
            db.session.commit()
            photo_id = image.id

        with patch("app.photo_storage.upload_photo", return_value=(
            "https://res.cloudinary.com/test-cloud/image/upload/v1/old.png",
            "remate/migrated/old",
        )), patch("app.photo_storage.urlopen") as open_url:
            open_url.return_value.__enter__.return_value.read.return_value = b"wrong"
            result = self.app.test_cli_runner().invoke(args=["migrate-photos-to-cloudinary"])
            self.assertNotEqual(result.exit_code, 0)
            with self.app.app_context():
                image = db.session.get(AuctionImage, photo_id)
                self.assertEqual(image.data, data)
                self.assertIsNone(image.cloud_url)

            open_url.return_value.__enter__.return_value.read.return_value = data
            result = self.app.test_cli_runner().invoke(args=["migrate-photos-to-cloudinary"])
            self.assertEqual(result.exit_code, 0, result.output)
            with self.app.app_context():
                image = db.session.get(AuctionImage, photo_id)
                self.assertIsNone(image.data)
                self.assertEqual(image.cloud_public_id, "remate/migrated/old")
            result = self.app.test_cli_runner().invoke(args=["migrate-photos-to-cloudinary"])
            self.assertIn("Fotos migradas en esta ejecución: 0", result.output)

    def test_creates_groups_separately_and_assigns_lots_to_them(self):
        self.login()
        response = self.client.post(
            "/area-privada/grupos",
            data={"csrf_token": self.csrf_token(), "name": "Remate de junio"},
            follow_redirects=True,
        )
        self.assertIn("Se creó el grupo", response.get_data(as_text=True))
        with self.app.app_context():
            group = AuctionGroup.query.filter_by(name="Remate de junio").one()
            group_id = group.id

        self.client.post(
            "/area-privada/lotes",
            data={
                "csrf_token": self.csrf_token(),
                "title": "Lote de prueba",
                "description": "Descripción",
                "lot_number": "J-01",
                "group_id": str(group_id),
                "starting_price": "100",
                "commission_percent": "20",
                "quantity": "1",
                "sale_mode": "lot",
                "start_mode": "now",
                "closes_on": (
                    datetime.now(timezone.utc)
                    .astimezone(ZoneInfo("America/Montevideo"))
                    .date()
                    + timedelta(days=2)
                ).isoformat(),
            },
            follow_redirects=True,
        )
        with self.app.app_context():
            auction = Auction.query.one()
            self.assertEqual(auction.group_id, group_id)
            self.assertEqual(auction.group_name, "Remate de junio")
            self.assertEqual(auction.closes_at_montevideo.hour, 22)

    def test_new_lot_form_defaults_commission_to_twenty_percent(self):
        self.login()
        dashboard = self.client.get("/area-privada/panel").get_data(as_text=True)
        self.assertIn('id="commission" name="commission_percent"', dashboard)
        self.assertIn('value="20" required', dashboard)
        self.assertIn('value="UYU" selected', dashboard)
        self.assertIn("Dólares (USD)", dashboard)
        self.create_lot("COM-20")
        with self.app.app_context():
            auction = Auction.query.one()
            self.assertEqual(auction.commission_percent, Decimal("20.00"))
            self.assertEqual(auction.currency, "UYU")

    def test_rejects_unsupported_currency_for_new_lots(self):
        self.login()
        response = self.create_lot("BAD-CURRENCY", currency="EUR")
        self.assertIn(
            "Seleccioná pesos uruguayos o dólares",
            response.get_data(as_text=True),
        )
        with self.app.app_context():
            self.assertEqual(Auction.query.count(), 0)

    def test_creates_usd_lot_and_displays_its_currency(self):
        self.login()
        response = self.create_lot("USD-01", currency="USD")
        self.assertIn("US$ 100.00", response.get_data(as_text=True))
        with self.app.app_context():
            auction = Auction.query.one()
            auction_id = auction.id
            self.assertEqual(auction.currency, "USD")

        self.login_user()
        detail = self.client.get(f"/subasta/{auction_id}").get_data(as_text=True)
        self.assertIn("US$ 100.00", detail)
        self.assertIn("Aceptar precio base US$ 100.00", detail)
        self.assertIn("cada nueva puja aumenta US$ 50", detail)
        self.assertNotIn('name="amount"', detail)

    def test_edits_an_existing_lot_and_saves_its_fields_and_photos(self):
        self.login()
        self.create_lot(
            "EDIT-01",
            photos=[(BytesIO(b"\x89PNG\r\n\x1a\nold"), "old.png")],
        )
        with self.app.app_context():
            auction = Auction.query.one()
            auction.starts_at = auction.starts_at.replace(second=37, microsecond=123456)
            auction.closes_at = auction.closes_at.replace(second=37, microsecond=123456)
            db.session.commit()
            auction = db.session.get(Auction, auction.id)
            auction_id = auction.id
            group_id = auction.group_id
            old_photo_id = auction.photos[0].id
            original_starts_at = auction.starts_at
            starts_at = auction.starts_at_montevideo.strftime("%Y-%m-%dT%H:%M")
            closes_on = auction.closes_at_montevideo.strftime("%Y-%m-%d")

        edit_url = f"/area-privada/lotes/{auction_id}/editar"
        edit_page = self.client.get(edit_url)
        self.assertEqual(edit_page.status_code, 200)
        self.assertIn(b"Guardar cambios", edit_page.data)
        dashboard = self.client.get("/area-privada/panel")
        self.assertIn(edit_url.encode(), dashboard.data)

        response = self.client.post(
            edit_url,
            data={
                "csrf_token": self.csrf_token(),
                "title": "Artículo actualizado",
                "description": "Descripción corregida",
                "lot_number": "EDIT-02",
                "group_id": str(group_id),
                "starting_price": "125.50",
                "currency": "USD",
                "commission_percent": "15",
                "quantity": "4",
                "sale_mode": "lot",
                "starts_at": starts_at,
                "closes_on": closes_on,
                "remove_photo_ids": str(old_photo_id),
                "photos": (BytesIO(b"\x89PNG\r\n\x1a\nnew"), "new.png"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertIn("se actualizó correctamente", response.get_data(as_text=True))

        with self.app.app_context():
            auction = db.session.get(Auction, auction_id)
            self.assertEqual(auction.title, "Artículo actualizado")
            self.assertEqual(auction.description, "Descripción corregida")
            self.assertEqual(auction.lot_number, "EDIT-02")
            self.assertEqual(auction.starting_price, Decimal("125.50"))
            self.assertEqual(auction.current_price, Decimal("125.50"))
            self.assertEqual(auction.currency, "USD")
            self.assertEqual(auction.commission_percent, Decimal("15.00"))
            self.assertEqual(auction.quantity, 4)
            self.assertEqual(auction.sale_mode, "lot")
            self.assertEqual(auction.starts_at, original_starts_at)
            self.assertEqual(auction.closes_at_montevideo.strftime("%H:%M"), "22:00")
            self.assertEqual(len(auction.photos), 1)
            self.assertEqual(auction.photos[0].filename, "new.png")

    def test_editing_lot_dates_is_explicit_and_updates_countdown(self):
        self.login()
        self.create_lot("EDIT-TIME")
        with self.app.app_context():
            auction = Auction.query.one()
            auction_id = auction.id
            group_id = auction.group_id
            new_start = (datetime.now(timezone.utc) + timedelta(days=2)).astimezone(
                ZoneInfo("America/Montevideo")
            )
            new_close_date = new_start.date() + timedelta(days=1)

        response = self.client.post(
            f"/area-privada/lotes/{auction_id}/editar",
            data={
                "csrf_token": self.csrf_token(),
                "title": "Artículo actualizado",
                "description": "Descripción corregida",
                "lot_number": "EDIT-TIME",
                "group_id": str(group_id),
                "starting_price": "100",
                "commission_percent": "20",
                "quantity": "3",
                "sale_mode": "units",
                "starts_at": new_start.strftime("%Y-%m-%dT%H:%M"),
                "closes_on": new_close_date.isoformat(),
            },
            follow_redirects=True,
        )
        self.assertIn("se actualizó correctamente", response.get_data(as_text=True))

        with self.app.app_context():
            auction = db.session.get(Auction, auction_id)
            self.assertEqual(
                auction.starts_at,
                new_start.astimezone(timezone.utc).replace(
                    second=0, microsecond=0, tzinfo=None
                ),
            )
            self.assertEqual(
                auction.closes_at,
                datetime.combine(
                    new_close_date,
                    datetime.min.time().replace(hour=22),
                    tzinfo=ZoneInfo("America/Montevideo"),
                ).astimezone(timezone.utc).replace(
                    second=0, microsecond=0, tzinfo=None
                ),
            )

    def test_editing_a_lot_with_bids_preserves_auction_terms(self):
        self.login()
        self.create_lot("LOCKED-01")
        user_id = self.login_user()
        with self.app.app_context():
            auction = Auction.query.one()
            auction_id = auction.id
            group_id = auction.group_id
            starts_at = auction.starts_at
            closes_at = auction.closes_at
            db.session.add(
                Bid(amount=Decimal("150.00"), auction=auction, user_id=user_id)
            )
            auction.current_price = Decimal("150.00")
            db.session.commit()

        edit_url = f"/area-privada/lotes/{auction_id}/editar"
        edit_page = self.client.get(edit_url)
        self.assertIn(b"tiene pujas o pagos registrados", edit_page.data)
        response = self.client.post(
            edit_url,
            data={
                "csrf_token": self.csrf_token(),
                "title": "Artículo corregido",
                "description": "Descripción corregida",
                "lot_number": "ALTERADO",
                "group_id": str(group_id),
                "starting_price": "1",
                "commission_percent": "99",
                "quantity": "100",
                "sale_mode": "lot",
            },
            follow_redirects=True,
        )
        self.assertIn("se actualizó correctamente", response.get_data(as_text=True))

        with self.app.app_context():
            auction = db.session.get(Auction, auction_id)
            self.assertEqual(auction.title, "Artículo corregido")
            self.assertEqual(auction.description, "Descripción corregida")
            self.assertEqual(auction.lot_number, "LOCKED-01")
            self.assertEqual(auction.starting_price, Decimal("100.00"))
            self.assertEqual(auction.current_price, Decimal("150.00"))
            self.assertEqual(auction.commission_percent, Decimal("20.00"))
            self.assertEqual(auction.quantity, 3)
            self.assertEqual(auction.sale_mode, "units")
            self.assertEqual(auction.starts_at, starts_at)
            self.assertEqual(auction.closes_at, closes_at)

    def test_finished_lot_can_be_relaunched_without_losing_previous_bids(self):
        self.login()
        self.create_lot(
            "RELIST-01", photos=[(BytesIO(b"\x89PNG\r\n\x1a\nimage"), "photo.png")]
        )
        user_id = self.login_user()
        with self.app.app_context():
            previous = Auction.query.one()
            previous_id = previous.id
            previous.starts_at = datetime.now(timezone.utc) - timedelta(days=2)
            previous.closes_at = datetime.now(timezone.utc) - timedelta(days=1)
            previous.current_price = Decimal("150.00")
            db.session.add(
                Bid(amount=Decimal("150.00"), auction=previous, user_id=user_id)
            )
            db.session.commit()

        edit_url = f"/area-privada/lotes/{previous_id}/editar"
        edit_page = self.client.get(edit_url)
        self.assertIn(
            b"Publicar este art\xc3\xadculo en un nuevo remate",
            edit_page.data,
        )
        self.assertIn(b"Publicar pr\xc3\xb3ximamente", edit_page.data)
        self.assertIn(
            "onsubmit=\"return confirm('Este lote ya fue vendido, ¿está seguro que quiere volver a publicarlo?');\"",
            edit_page.get_data(as_text=True),
        )
        starts_at = (datetime.now(timezone.utc) + timedelta(days=1)).astimezone(
            ZoneInfo("America/Montevideo")
        )
        closes_on = (starts_at.date() + timedelta(days=2)).isoformat()
        response = self.client.post(
            edit_url,
            data={
                "csrf_token": self.csrf_token(),
                "action": "relaunch",
                "title": "Artículo relanzado",
                "description": "Nueva descripción del artículo",
                "lot_number": "RELIST-02",
                "group_id": str(self.created_groups["Colección"]),
                "starting_price": "200",
                "commission_percent": "20",
                "quantity": "2",
                "sale_mode": "lot",
                "start_mode": "scheduled",
                "starts_at": starts_at.strftime("%Y-%m-%dT%H:%M"),
                "closes_on": closes_on,
            },
            follow_redirects=True,
        )
        self.assertIn("se publicó nuevamente", response.get_data(as_text=True))

        with self.app.app_context():
            previous = db.session.get(Auction, previous_id)
            relaunch = Auction.query.filter_by(lot_number="RELIST-02").one()
            self.assertEqual(previous.title, "Artículo RELIST-01")
            self.assertEqual(previous.bid_count, 1)
            self.assertEqual(previous.current_price, Decimal("150.00"))
            self.assertEqual(relaunch.title, "Artículo relanzado")
            self.assertEqual(relaunch.description, "Nueva descripción del artículo")
            self.assertEqual(relaunch.starting_price, Decimal("100.00"))
            self.assertEqual(relaunch.current_price, Decimal("100.00"))
            self.assertEqual(relaunch.bid_count, 0)
            self.assertEqual(relaunch.photos[0].cloud_url, previous.photos[0].cloud_url)
            self.assertEqual(
                relaunch.photos[0].cloud_public_id, previous.photos[0].cloud_public_id
            )
            self.assertIsNone(relaunch.photos[0].data)
            self.assertTrue(relaunch.is_upcoming)
            self.assertEqual(relaunch.closes_at_montevideo.hour, 22)
            self.assertEqual(relaunch.lot_identity_id, previous_id)
            relaunch_id = relaunch.id

        page = self.client.get("/area-privada/panel").get_data(as_text=True)
        self.assertIn('<span class="auction-count">1 lote</span>', page)
        self.assertIn("Rondas anteriores (1)", page)
        self.assertIn(f'name="auction_ids" value="{relaunch_id}" form=', page)
        self.assertNotIn(f'name="auction_ids" value="{previous_id}" form=', page)
        self.assertIn(f"/area-privada/lotes/{previous_id}/editar", page)
        history = self.client.get("/area-privada/historial-pujas").get_data(as_text=True)
        self.assertIn("Artículo RELIST-01", history)

        duplicate = self.client.post(
            edit_url,
            data={
                "csrf_token": self.csrf_token(),
                "action": "relaunch",
                "title": "Otro nombre",
                "description": "Descripción",
                "lot_number": "RELIST-03",
                "commission_percent": "20",
                "quantity": "1",
                "sale_mode": "lot",
                "start_mode": "now",
                "closes_on": closes_on,
            },
            follow_redirects=True,
        )
        self.assertIn("ya tiene una publicación activa o próxima", duplicate.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(Auction.query.count(), 2)

    def test_finished_lot_can_be_relaunched_immediately(self):
        self.login()
        self.create_lot("RELIST-NOW-01")
        user_id = self.login_user()
        with self.app.app_context():
            previous = Auction.query.one()
            previous_id = previous.id
            previous.starts_at = datetime.now(timezone.utc) - timedelta(days=2)
            previous.closes_at = datetime.now(timezone.utc) - timedelta(days=1)
            db.session.add(
                Bid(amount=Decimal("150.00"), auction=previous, user_id=user_id)
            )
            db.session.commit()

        response = self.client.post(
            f"/area-privada/lotes/{previous_id}/editar",
            data={
                "csrf_token": self.csrf_token(),
                "action": "relaunch",
                "title": "Artículo disponible ahora",
                "description": "Descripción del artículo",
                "lot_number": "RELIST-NOW-02",
                "group_id": str(self.created_groups["Colección"]),
                "starting_price": "200",
                "commission_percent": "20",
                "quantity": "1",
                "sale_mode": "lot",
                "start_mode": "now",
                "closes_on": (
                    datetime.now(timezone.utc)
                    .astimezone(ZoneInfo("America/Montevideo"))
                    .date()
                    + timedelta(days=2)
                ).isoformat(),
            },
            follow_redirects=True,
        )
        self.assertIn("se publicó nuevamente", response.get_data(as_text=True))
        with self.app.app_context():
            relaunch = Auction.query.filter_by(lot_number="RELIST-NOW-02").one()
            self.assertTrue(relaunch.is_active)
            self.assertFalse(relaunch.is_upcoming)
            self.assertEqual(relaunch.closes_at_montevideo.hour, 22)

    def test_online_duration_limit_on_create_edit_and_relaunch(self):
        self.login()
        start = (
            datetime.now(timezone.utc) + timedelta(days=2)
        ).astimezone(ZoneInfo("America/Montevideo")).replace(
            hour=22, minute=0, second=0, microsecond=0
        )
        closes_on = (start.date() + timedelta(days=30)).isoformat()
        # Starting the previous day makes the same closing date 31 days away.
        early_start = (start - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
        valid_start = start.strftime("%Y-%m-%dT%H:%M")
        invalid = self.create_lot(
            "D-721",
            start_mode="scheduled",
            starts_at=early_start,
            closes_on=closes_on,
        )
        self.assertIn("entre 1 hora y 30 días", invalid.get_data(as_text=True))
        too_short = self.create_lot(
            "D-SHORT",
            start_mode="scheduled",
            starts_at=(start - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M"),
            closes_on=start.date().isoformat(),
        )
        self.assertIn("entre 1 hora y 30 días", too_short.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(Auction.query.count(), 0)

        self.create_lot(
            "D-720",
            start_mode="scheduled",
            starts_at=valid_start,
            closes_on=closes_on,
        )
        with self.app.app_context():
            auction = Auction.query.one()
            auction_id = auction.id
            self.assertEqual(auction.closes_at - auction.starts_at, timedelta(days=30))
            self.assertEqual(auction.closes_at_montevideo.hour, 22)

        edit_url = f"/area-privada/lotes/{auction_id}/editar"
        data = {
            "csrf_token": self.csrf_token(),
            "title": "Artículo D-720",
            "description": "Descripción del artículo",
            "lot_number": "D-720",
            "group_id": str(self.created_groups["Colección"]),
            "starting_price": "100",
            "currency": "UYU",
            "commission_percent": "20",
            "quantity": "3",
            "sale_mode": "units",
            "starts_at": early_start,
            "closes_on": closes_on,
        }
        invalid_edit = self.client.post(edit_url, data=data, follow_redirects=True)
        self.assertIn("entre 1 hora y 30 días", invalid_edit.get_data(as_text=True))
        data["starts_at"] = valid_start
        valid_edit = self.client.post(edit_url, data=data, follow_redirects=True)
        self.assertIn("se actualizó correctamente", valid_edit.get_data(as_text=True))

        with self.app.app_context():
            auction = db.session.get(Auction, auction_id)
            auction.starts_at = datetime.now(timezone.utc) - timedelta(days=2)
            auction.closes_at = datetime.now(timezone.utc) - timedelta(days=1)
            db.session.commit()
        data["action"] = "relaunch"
        data["start_mode"] = "scheduled"
        data["starts_at"] = early_start
        invalid_relaunch = self.client.post(edit_url, data=data, follow_redirects=True)
        self.assertIn("entre 1 hora y 30 días", invalid_relaunch.get_data(as_text=True))
        data["starts_at"] = valid_start
        valid_relaunch = self.client.post(edit_url, data=data, follow_redirects=True)
        self.assertIn("se publicó nuevamente", valid_relaunch.get_data(as_text=True))
        with self.app.app_context():
            relaunch = Auction.query.filter(Auction.id != auction_id).one()
            self.assertEqual(relaunch.closes_at - relaunch.starts_at, timedelta(days=30))

    def test_in_person_duration_cannot_exceed_thirty_days(self):
        self.login()
        start = (datetime.now(timezone.utc) + timedelta(days=1)).astimezone(
            ZoneInfo("America/Montevideo")
        ).replace(hour=9, minute=0, second=0, microsecond=0)
        start_text = start.strftime("%Y-%m-%dT%H:%M")
        valid_close = (start + timedelta(days=30)).strftime("%Y-%m-%dT%H:%M")
        invalid_close = (start + timedelta(days=30, minutes=1)).strftime("%Y-%m-%dT%H:%M")
        invalid = self.create_lot(
            "LOCAL-LONG", is_in_person="on", starts_at=start_text, closes_at=invalid_close,
        )
        self.assertIn("no puede superar los 30 días", invalid.get_data(as_text=True))
        self.create_lot(
            "LOCAL-MAX", is_in_person="on", starts_at=start_text, closes_at=valid_close,
        )
        with self.app.app_context():
            auction = Auction.query.one()
            auction_id = auction.id
            self.assertEqual(auction.closes_at - auction.starts_at, timedelta(days=30))
        data = {
            "csrf_token": self.csrf_token(),
            "title": "Artículo LOCAL-MAX",
            "description": "Descripción del artículo",
            "lot_number": "LOCAL-MAX",
            "group_id": str(self.created_groups["Colección"]),
            "commission_percent": "20",
            "quantity": "3",
            "sale_mode": "units",
            "starts_at": start_text,
            "closes_at": invalid_close,
        }
        invalid_edit = self.client.post(
            f"/area-privada/lotes/{auction_id}/editar", data=data, follow_redirects=True
        )
        self.assertIn("no puede superar los 30 días", invalid_edit.get_data(as_text=True))

    def test_can_delete_selected_lots_and_then_the_entire_empty_group(self):
        self.login()
        self.create_lot("DEL-01")
        self.create_lot("DEL-02")
        self.create_lot("DEL-03")
        group_id = self.created_groups["Colección"]

        response = self.client.post(
            f"/area-privada/grupos/{group_id}/lotes/eliminar",
            data={
                "csrf_token": self.csrf_token(),
                "auction_ids": ["1", "2"],
            },
            follow_redirects=True,
        )
        self.assertIn("Se eliminaron 2 lote(s)", response.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(Auction.query.count(), 1)

        response = self.client.post(
            f"/area-privada/grupos/{group_id}/eliminar",
            data={"csrf_token": self.csrf_token()},
            follow_redirects=True,
        )
        self.assertIn("Se eliminó el grupo", response.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(Auction.query.count(), 0)
            self.assertEqual(AuctionGroup.query.count(), 0)

    def test_group_and_lot_deletion_requires_confirmation_for_unpaid_sale(self):
        self.login()
        self.create_lot("KEEP-01")
        group_id = self.created_groups["Colección"]
        with self.app.app_context():
            auction = Auction.query.one()
            auction_id = auction.id
            auction.closes_at = datetime.now(timezone.utc) - timedelta(minutes=5)
            bidder = User(username="bidder", email="bidder@example.test")
            bidder.set_password("safe-password")
            db.session.add(bidder)
            db.session.flush()
            db.session.add(Bid(amount=150, auction=auction, bidder=bidder))
            db.session.commit()

        response = self.client.post(
            f"/area-privada/grupos/{group_id}/lotes/eliminar",
            data={"csrf_token": self.csrf_token(), "auction_ids": [str(auction_id)]},
            follow_redirects=True,
        )
        self.assertIn("Este lote aún no se ha pagado", response.get_data(as_text=True))
        response = self.client.post(
            f"/area-privada/grupos/{group_id}/eliminar",
            data={"csrf_token": self.csrf_token()},
            follow_redirects=True,
        )
        self.assertIn("Este lote aún no se ha pagado", response.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(Auction.query.count(), 1)
            self.assertEqual(Bid.query.count(), 1)

        response = self.client.post(
            f"/area-privada/grupos/{group_id}/eliminar",
            data={"csrf_token": self.csrf_token(), "confirm_delete": "1",
                  "confirmed_auction_ids": [str(auction_id)]},
            follow_redirects=True,
        )
        self.assertIn("Se eliminó el grupo", response.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(Auction.query.count(), 0)
            self.assertEqual(Bid.query.count(), 0)

    def test_delete_paid_sale_removes_related_records_with_foreign_keys(self):
        self.login()
        self.create_lot("DELETE-PAID")
        user_id = self.login_user("delete-winner")
        group_id = self.created_groups["Colección"]
        with self.app.app_context():
            db.session.execute(db.text("PRAGMA foreign_keys=ON"))
            auction = Auction.query.one()
            auction_id = auction.id
            auction.closes_at = datetime.now(timezone.utc) - timedelta(minutes=5)
            bid1 = Bid(amount=100, auction=auction, user_id=user_id)
            bid2 = Bid(amount=150, auction=auction, user_id=user_id)
            db.session.add_all([bid1, bid2])
            db.session.flush()
            db.session.add_all([
                AuctionPayment(auction=auction, user_id=user_id, method="prex", status="paid", amount=540),
                AuctionFavorite(auction_id=auction_id, user_id=user_id),
                AuctionClosingReminder(auction_id=auction_id, user_id=user_id),
                AuctionCompletionNotification(auction_id=auction_id),
                AuctionReminder(auction=auction, user_id=user_id),
                AuctionOutbidNotification(outbid_bid_id=bid1.id, replacement_bid_id=bid2.id),
            ])
            db.session.commit()
        path = f"/area-privada/grupos/{group_id}/lotes/eliminar"
        response = self.client.post(path, data={"csrf_token": self.csrf_token(), "auction_ids": [str(auction_id)]})
        self.assertIn("Confirmar eliminación", response.get_data(as_text=True))
        self.assertNotIn("aún no se ha pagado", response.get_data(as_text=True))
        response = self.client.post(path, data={"csrf_token": self.csrf_token(),
            "auction_ids": [str(auction_id)], "confirmed_auction_ids": [str(auction_id)],
            "confirm_delete": "1"}, follow_redirects=True)
        self.assertIn("Se eliminaron 1 lote(s)", response.get_data(as_text=True))
        with self.app.app_context():
            for model in (Auction, Bid, AuctionPayment, AuctionFavorite, AuctionClosingReminder,
                          AuctionCompletionNotification, AuctionReminder, AuctionOutbidNotification):
                self.assertEqual(model.query.count(), 0, model.__name__)
            self.assertIsNotNone(db.session.get(User, user_id))

    def test_sales_payment_can_be_confirmed_and_reverted(self):
        self.login()
        self.create_lot("PAY-ADMIN")
        winner_id = self.login_user("admin-winner")
        with self.app.app_context():
            auction = Auction.query.one()
            auction_id = auction.id
            auction.closes_at = datetime.now(timezone.utc) - timedelta(minutes=5)
            auction.current_price = 150
            db.session.add(Bid(amount=150, auction=auction, user_id=winner_id))
            db.session.commit()
        path = f"/area-privada/ventas/{auction_id}/pago"
        page = self.client.get("/area-privada/ventas").get_data(as_text=True)
        self.assertIn("Marcar como pagado", page)
        self.assertEqual(self.client.post(path, data={"status": "paid"}).status_code, 400)
        self.assertEqual(self.client.post(path, data={"csrf_token": self.csrf_token(), "status": "invalid"}).status_code, 400)
        self.client.post(path, data={"csrf_token": self.csrf_token(), "status": "paid"})
        with self.app.app_context():
            self.assertEqual(AuctionPayment.query.count(), 0)
        self.client.post(path, data={"csrf_token": self.csrf_token(), "status": "paid", "units": "2"})
        with self.app.app_context():
            payment = AuctionPayment.query.one()
            self.assertEqual((payment.status, payment.user_id, payment.method, payment.amount, payment.units),
                             ("paid", winner_id, "not_specified", Decimal("360.00"), 2))
        self.assertIn("Marcar como pendiente", self.client.get("/area-privada/ventas").get_data(as_text=True))
        self.assertIn("Pagado", self.client.get("/cuenta").get_data(as_text=True))
        response = self.client.post(f"/cuenta/subasta/{auction_id}/pagar",
                                    data={"csrf_token": self.csrf_token(), "method": "prex"})
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            self.assertEqual(AuctionPayment.query.one().status, "paid")
        self.client.post(path, data={"csrf_token": self.csrf_token(), "status": "pending"})
        with self.app.app_context():
            self.assertEqual(AuctionPayment.query.one().status, "pending")
        self.assertIn("Elegir cómo pagar", self.client.get("/cuenta").get_data(as_text=True))

    def test_account_lists_finished_participated_lots_for_24_hours(self):
        self.login()
        self.create_lot("RECENT-01")
        self.create_lot("OLD-01")
        winner_id = self.login_user("other-winner")
        loser_id = self.login_user("loser")
        with self.app.app_context():
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            for lot, hours in (("RECENT-01", 2), ("OLD-01", 25)):
                auction = Auction.query.filter_by(lot_number=lot).one()
                auction.starts_at = now - timedelta(hours=hours + 1)
                auction.closes_at = now - timedelta(hours=hours)
                db.session.add(Bid(amount=100, auction=auction, user_id=loser_id))
                db.session.add(Bid(amount=150, auction=auction, user_id=winner_id))
            db.session.commit()
        page = self.client.get("/cuenta").get_data(as_text=True)
        self.assertIn("Artículo RECENT-01", page)
        self.assertNotIn("Artículo OLD-01", page)

    def test_existing_payment_method_is_preserved_when_marked_paid(self):
        self.login()
        self.create_lot("PAY-EXISTING")
        winner_id = self.login_user("existing-winner")
        with self.app.app_context():
            auction = Auction.query.one()
            auction_id = auction.id
            auction.closes_at = datetime.now(timezone.utc) - timedelta(minutes=5)
            db.session.add_all([
                Bid(amount=150, auction=auction, user_id=winner_id),
                AuctionPayment(auction=auction, user_id=winner_id, method="prex",
                               amount=540, units=3, status="pending"),
            ])
            db.session.commit()
        self.client.post(f"/area-privada/ventas/{auction_id}/pago",
                         data={"csrf_token": self.csrf_token(), "status": "paid"})
        with self.app.app_context():
            payment = AuctionPayment.query.one()
            self.assertEqual((payment.method, payment.status), ("prex", "paid"))

    def test_group_delete_reconfirms_if_lots_change(self):
        self.login()
        self.create_lot("GROUP-OLD")
        group_id = self.created_groups["Colección"]
        user_id = self.login_user("group-winner")
        with self.app.app_context():
            auction = Auction.query.one()
            auction_id = auction.id
            auction.closes_at = datetime.now(timezone.utc) - timedelta(minutes=5)
            db.session.add(Bid(amount=150, auction=auction, user_id=user_id))
            db.session.commit()
        path = f"/area-privada/grupos/{group_id}/eliminar"
        response = self.client.post(path, data={"csrf_token": self.csrf_token()})
        self.assertIn("Este lote aún no se ha pagado", response.get_data(as_text=True))
        self.create_lot("GROUP-NEW")
        response = self.client.post(path, data={"csrf_token": self.csrf_token(),
            "confirm_delete": "1", "confirmed_auction_ids": [str(auction_id)]})
        self.assertIn("GROUP-NEW", response.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(Auction.query.count(), 2)

    def test_only_five_active_lots_per_group_can_be_featured(self):
        self.login()
        for index in range(1, 6):
            self.create_lot(f"F-{index}", featured=True)

        response = self.create_lot("F-6", featured=True)
        self.assertIn("máximo cinco", response.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(Auction.query.count(), 5)
            self.assertEqual(
                Auction.query.filter_by(featured_on_home=True).count(), 5
            )

    def test_homepage_allows_at_most_five_featured_groups(self):
        self.login()
        for index in range(1, 6):
            self.create_lot(
                f"G-{index}",
                featured=True,
                group_name=f"Grupo {index}",
            )

        response = self.create_lot(
            "G-6",
            featured=True,
            group_name="Grupo 6",
        )
        self.assertIn("cinco grupos", response.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(Auction.query.count(), 5)

    def test_non_featured_lots_only_appear_in_active_list(self):
        self.login()
        self.create_lot("A-01", featured=False)

        self.assertNotIn(b"Art\xc3\xadculo A-01", self.client.get("/").data)
        self.assertIn(
            b"Art\xc3\xadculo A-01", self.client.get("/subastas-activas").data
        )

    def test_active_upcoming_and_sold_lots_are_separated(self):
        self.login()
        self.create_lot("LIVE-01")
        upcoming_start = (datetime.now(timezone.utc) + timedelta(hours=25)).astimezone(
            ZoneInfo("America/Montevideo")
        )
        self.create_lot(
            "FUTURE-01",
            start_mode="scheduled",
            starts_at=upcoming_start.strftime("%Y-%m-%dT%H:%M"),
        )
        self.create_lot("SOLD-01")
        self.create_lot("ENDED-01")

        with self.app.app_context():
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            sold = Auction.query.filter_by(lot_number="SOLD-01").one()
            sold.starts_at = now - timedelta(hours=1)
            sold.closes_at = now - timedelta(minutes=5)
            sold.current_price = Decimal("150")
            ended_without_bids = Auction.query.filter_by(lot_number="ENDED-01").one()
            ended_without_bids.starts_at = now - timedelta(hours=2)
            ended_without_bids.closes_at = now - timedelta(hours=1)
            bidder = User(
                username="soldwinner",
                full_name="Sold Winner",
                email="soldwinner@example.test",
                phone="099123456",
                shipping_address="18 de Julio 1000",
                city="Montevideo",
                postal_code="11100",
            )
            bidder.set_password("safe-password")
            db.session.add(bidder)
            db.session.flush()
            db.session.add(Bid(amount=Decimal("150"), auction=sold, bidder=bidder))
            db.session.commit()

        active_page = self.client.get("/subastas-activas").get_data(as_text=True)
        upcoming_page = self.client.get("/proximas-subastas").get_data(as_text=True)

        self.assertIn("Artículo LIVE-01", active_page)
        self.assertIn("data-auction-countdown", active_page)
        self.assertNotIn("Artículo FUTURE-01", active_page)
        self.assertNotIn("Artículo SOLD-01", active_page)
        self.assertNotIn("Artículo ENDED-01", active_page)
        self.assertNotIn("Lotes subastados", active_page)
        self.assertIn("Artículo FUTURE-01", upcoming_page)
        self.assertNotIn("Artículo LIVE-01", upcoming_page)
        self.assertNotIn("Artículo SOLD-01", upcoming_page)
        self.assertEqual(
            self.client.get("/articulos-en-remate").status_code,
            200,
        )
        with self.app.app_context():
            sold_id = Auction.query.filter_by(lot_number="SOLD-01").one().id
            ended_without_bids_id = (
                Auction.query.filter_by(lot_number="ENDED-01").one().id
            )
        self.assertNotIn(f'href="/subasta/{sold_id}"', active_page)
        result_page = self.client.get(f"/subasta/{sold_id}")
        self.assertEqual(result_page.status_code, 200)
        result_html = result_page.get_data(as_text=True)
        self.assertNotIn("soldwinner", result_html)
        self.assertIn("$U 150.00", result_html)
        self.assertEqual(
            self.client.get(f"/subasta/{ended_without_bids_id}").status_code,
            404,
        )

    def test_unsold_lots_are_hidden_publicly_and_can_be_relaunched(self):
        self.login()
        self.create_lot("UNSOLD-01")
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        closes_on = (
            datetime.now(timezone.utc).astimezone(ZoneInfo("America/Montevideo")).date()
            + timedelta(days=2)
        ).isoformat()
        with self.app.app_context():
            auction = Auction.query.filter_by(lot_number="UNSOLD-01").one()
            auction_id = auction.id
            auction.starts_at = now - timedelta(hours=25)
            auction.closes_at = now - timedelta(hours=24)
            db.session.commit()

        with patch("routes.auction.utc_now_naive", return_value=now - timedelta(microseconds=1)):
            before = self.client.get("/subastas-activas").get_data(as_text=True)
        self.assertNotIn("Artículo UNSOLD-01", before)
        self.assertEqual(self.client.get(f"/subasta/{auction_id}").status_code, 404)

        with patch("routes.auction.utc_now_naive", return_value=now):
            at_deadline = self.client.get("/subastas-activas").get_data(as_text=True)
        self.assertNotIn("Artículo UNSOLD-01", at_deadline)

        private_page = self.client.get("/area-privada/panel").get_data(as_text=True)
        self.assertIn("Artículo UNSOLD-01", private_page)
        edit_page = self.client.get(
            f"/area-privada/lotes/{auction_id}/editar"
        ).get_data(as_text=True)
        self.assertIn('name="action" value="relaunch"', edit_page)
        self.assertNotIn("Este lote ya fue vendido", edit_page)

        response = self.client.post(
            f"/area-privada/lotes/{auction_id}/editar",
            data={
                "csrf_token": self.csrf_token(),
                "action": "relaunch",
                "title": "Artículo republicado",
                "description": "Descripción del artículo",
                "lot_number": "UNSOLD-01",
                "group_id": str(self.created_groups["Colección"]),
                "starting_price": "100",
                "commission_percent": "20",
                "quantity": "1",
                "sale_mode": "lot",
                "start_mode": "now",
                "closes_on": closes_on,
            },
            follow_redirects=True,
        )
        self.assertIn("se publicó nuevamente", response.get_data(as_text=True))
        with self.app.app_context():
            original = db.session.get(Auction, auction_id)
            self.assertEqual(original.bid_count, 0)
            self.assertEqual(Auction.query.count(), 2)
            relaunch = Auction.query.filter_by(title="Artículo republicado").one()
            self.assertTrue(relaunch.is_active)
            relaunch_id = relaunch.id
            starts_at = relaunch.starts_at_montevideo.strftime("%Y-%m-%dT%H:%M")

        edit_response = self.client.post(
            f"/area-privada/lotes/{relaunch_id}/editar",
            data={
                "csrf_token": self.csrf_token(),
                "title": "Artículo actualizado",
                "description": "Descripción del artículo",
                "lot_number": "UNSOLD-01",
                "group_id": str(self.created_groups["Colección"]),
                "starting_price": "100",
                "commission_percent": "20",
                "quantity": "1",
                "sale_mode": "lot",
                "starts_at": starts_at,
                "closes_on": closes_on,
            },
            follow_redirects=True,
        )
        self.assertIn("se actualizó correctamente", edit_response.get_data(as_text=True))

        with self.app.app_context():
            relaunch = db.session.get(Auction, relaunch_id)
            relaunch.starts_at = now - timedelta(hours=26)
            relaunch.closes_at = now - timedelta(hours=25)
            db.session.commit()

        second_response = self.client.post(
            f"/area-privada/lotes/{relaunch_id}/editar",
            data={
                "csrf_token": self.csrf_token(),
                "action": "relaunch",
                "title": "Artículo republicado otra vez",
                "description": "Descripción del artículo",
                "lot_number": "UNSOLD-01",
                "group_id": str(self.created_groups["Colección"]),
                "starting_price": "100",
                "commission_percent": "20",
                "quantity": "1",
                "sale_mode": "lot",
                "start_mode": "now",
                "closes_on": closes_on,
            },
            follow_redirects=True,
        )
        self.assertIn("se publicó nuevamente", second_response.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(Auction.query.count(), 3)
            self.assertTrue(
                Auction.query.filter_by(title="Artículo republicado otra vez").one().is_active
            )

    def test_republishing_uses_only_the_units_left_after_a_paid_sale(self):
        self.login()
        self.create_lot("STOCK-01", quantity="10")
        self.create_lot("STOCK-02", quantity="2")
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        with self.app.app_context():
            user = User(username="stock", email="stock@example.test")
            user.set_password("safe-password")
            db.session.add(user)
            db.session.flush()
            first, second = Auction.query.order_by(Auction.id).all()
            for auction, units in ((first, 3), (second, 2)):
                auction.starts_at = now - timedelta(days=2)
                auction.closes_at = now - timedelta(days=1)
                db.session.add_all([
                    Bid(auction=auction, user_id=user.id, amount=100),
                    AuctionPayment(auction=auction, user_id=user.id, method="prex",
                                   amount=360, units=units, status="paid"),
                ])
            db.session.commit()
            first_id, second_id, group_id = first.id, second.id, first.group_id

        url = f"/area-privada/grupos/{group_id}/lotes/republicar"
        selection = {
            "csrf_token": self.csrf_token(),
            "auction_ids": [str(first_id), str(second_id)],
        }
        chooser = self.client.post(url, data=selection).get_data(as_text=True)
        self.assertIn("quedan 7 de 10", chooser)
        self.assertIn("vendido completo): STOCK-02", chooser)
        self.assertNotIn(f'name="quantity_{second_id}"', chooser)

        closes_on = (datetime.now(ZoneInfo("America/Montevideo")).date() + timedelta(days=2)).isoformat()
        confirm = {**selection, "confirm": "1",
                   f"closes_on_{first_id}": closes_on, f"closes_on_{second_id}": closes_on}
        self.client.post(url, data={**confirm, f"quantity_{first_id}": "8"})
        with self.app.app_context():
            self.assertEqual(Auction.query.count(), 2)

        self.client.post(url, data={**confirm, f"quantity_{first_id}": "7"})
        with self.app.app_context():
            self.assertEqual(Auction.query.count(), 3)
            self.assertEqual(Auction.query.order_by(Auction.id.desc()).first().quantity, 7)

    def test_bulk_relaunch_adds_new_photos_after_the_copied_ones(self):
        self.login()
        png = b"\x89PNG\r\n\x1a\nfoto"
        self.create_lot("FOTO-01", photos=[(BytesIO(png), "original.png")])
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        with self.app.app_context():
            auction = Auction.query.one()
            auction.starts_at = now - timedelta(days=2)
            auction.closes_at = now - timedelta(days=1)
            db.session.commit()
            auction_id, group_id = auction.id, auction.group_id

        closes_on = (datetime.now(ZoneInfo("America/Montevideo")).date() + timedelta(days=2)).isoformat()
        self.client.post(
            f"/area-privada/grupos/{group_id}/lotes/republicar",
            data={
                "csrf_token": self.csrf_token(),
                "auction_ids": str(auction_id),
                "confirm": "1",
                f"closes_on_{auction_id}": closes_on,
                f"photos_{auction_id}": [(BytesIO(png), "camara.jpg")],
            },
            content_type="multipart/form-data",
        )
        with self.app.app_context():
            relaunched = Auction.query.filter(Auction.id != auction_id).one()
            self.assertEqual(
                [photo.filename for photo in sorted(relaunched.photos, key=lambda photo: photo.id)],
                ["original.png", "camara.jpg"],
            )

    def test_private_panel_search_matches_number_and_words_ignoring_accents(self):
        self.login()
        self.create_lot("LOTE-77", title="Lámpara antigua", description="Bronce macizo")
        self.create_lot("LOTE-88", title="Mesa", description="Roble")

        for query in ("lote-77", "lampara", "BRONCE antigua"):
            page = self.client.get("/area-privada/panel", query_string={"q": query}).get_data(as_text=True)
            self.assertIn("Lámpara antigua", page)
            self.assertNotIn("Roble", page)
            self.assertNotIn("<strong>Mesa</strong>", page)
        page = self.client.get("/area-privada/panel?q=inexistente").get_data(as_text=True)
        self.assertIn("No se encontraron lotes.", page)

    def test_bulk_relaunch_shows_one_row_per_lot_and_retains_previous_rounds(self):
        self.login()
        self.create_lot("BULK-01")
        self.create_lot("BULK-02")
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        with self.app.app_context():
            originals = Auction.query.order_by(Auction.id).all()
            for auction in originals:
                auction.starts_at = now - timedelta(days=2)
                auction.closes_at = now - timedelta(days=1)
            db.session.commit()
            bulk_ids = [auction.id for auction in originals]
            group_id = originals[0].group_id

        relaunch_url = f"/area-privada/grupos/{group_id}/lotes/republicar"
        selection = {
            "csrf_token": self.csrf_token(),
            "auction_ids": [str(value) for value in bulk_ids],
        }
        chooser = self.client.post(relaunch_url, data=selection).get_data(as_text=True)
        today = datetime.now(ZoneInfo("America/Montevideo")).date()
        for auction_id in bulk_ids:
            self.assertIn(f'name="closes_on_{auction_id}"', chooser)
        self.assertIn("30 días · cierra", chooser)
        self.assertNotIn("31 días", chooser)

        too_long = self.client.post(
            relaunch_url,
            data={
                **selection,
                "confirm": "1",
                f"closes_on_{bulk_ids[0]}": (today + timedelta(days=5)).isoformat(),
                f"closes_on_{bulk_ids[1]}": (today + timedelta(days=31)).isoformat(),
            },
            follow_redirects=True,
        )
        self.assertIn("Elegí un plazo de 1 a 30 días", too_long.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(Auction.query.count(), 2)

        chosen_dates = {
            bulk_ids[0]: today + timedelta(days=5),
            bulk_ids[1]: today + timedelta(days=30),
        }
        bulk_response = self.client.post(
            relaunch_url,
            data={
                **selection,
                "confirm": "1",
                **{
                    f"closes_on_{auction_id}": value.isoformat()
                    for auction_id, value in chosen_dates.items()
                },
            },
            follow_redirects=True,
        )
        page = bulk_response.get_data(as_text=True)
        self.assertIn("Se republicaron 2 lotes", page)
        self.assertIn('<span class="auction-count">2 lotes</span>', page)
        self.assertEqual(page.count("Rondas anteriores (1)"), 2)
        self.assertIn('form="bulk-delete-', page)
        self.assertIn(f'formaction="/area-privada/grupos/{group_id}/lotes/republicar"', page)
        with self.app.app_context():
            self.assertEqual(Auction.query.filter_by(group_id=group_id).count(), 4)
            republished = Auction.query.filter(
                Auction.id.notin_(bulk_ids),
                Auction.group_id == group_id,
            ).all()
            self.assertEqual({auction.lot_identity_id for auction in republished}, set(bulk_ids))
            for auction in republished:
                self.assertTrue(auction.is_active)
                self.assertEqual(
                    auction.closes_at_montevideo.date(),
                    chosen_dates[auction.lot_identity_id],
                )
                self.assertEqual(auction.closes_at_montevideo.hour, 22)

            republished[0].starts_at = now - timedelta(days=2)
            republished[0].closes_at = now - timedelta(days=1)
            previous_id = republished[0].lot_identity_id
            latest_id = republished[0].id
            db.session.commit()

        rejected = self.client.post(
            f"/area-privada/grupos/{group_id}/lotes/republicar",
            data={
                "csrf_token": self.csrf_token(),
                "auction_ids": [str(previous_id), str(latest_id)],
            },
            follow_redirects=True,
        )
        self.assertIn("Seleccioná solo una ronda de cada lote", rejected.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(Auction.query.filter_by(group_id=group_id).count(), 4)

    def test_scheduled_auction_can_be_subscribed_to_and_sends_one_email(self):
        self.login()
        start = (datetime.now(timezone.utc) + timedelta(hours=23)).astimezone(
            ZoneInfo("America/Montevideo")
        )
        self.create_lot(
            "S-01",
            start_mode="scheduled",
            starts_at=start.strftime("%Y-%m-%dT%H:%M"),
        )
        with self.app.app_context():
            auction = Auction.query.one()
            auction_id = auction.id
            user = User(
                username="bidder",
                full_name="Bidder Example",
                email="bidder@example.test",
                phone="099123456",
                shipping_address="18 de Julio 1000",
                city="Montevideo",
                postal_code="11100",
            )
            user.set_password("safe-password")
            db.session.add(user)
            db.session.commit()
            user_id = user.id
        with self.client.session_transaction() as session:
            session["user_id"] = user_id

        upcoming = self.client.get(f"/subasta/{auction_id}")
        self.assertIn(b"PR\xc3\x93XIMAMENTE", upcoming.data)
        self.assertIn(b"Notificame por mail", upcoming.data)
        self.assertNotIn(b"Este remate ya cerr\xc3\xb3", upcoming.data)

        response = self.client.post(
            f"/subasta/{auction_id}/notificar",
            data={"csrf_token": self.csrf_token()},
        )
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            reminder = AuctionReminder.query.one()
            self.assertEqual(reminder.user_id, user_id)
            self.assertIsNone(reminder.sent_at)

            now = datetime.now(timezone.utc)
            with patch("app.auction_reminders.smtplib.SMTP") as smtp_factory:
                self.assertEqual(send_due_auction_reminders(now=now), 1)
                self.assertEqual(send_due_auction_reminders(now=now), 0)
                smtp_factory.return_value.__enter__.return_value.starttls.assert_called_once()
                sent_message = (
                    smtp_factory.return_value.__enter__.return_value
                    .send_message.call_args.args[0]
                )
                self.assertEqual(sent_message["To"], "bidder@example.test")
                self.assertIn("subasta", sent_message["Subject"].lower())

            reminder = AuctionReminder.query.one()
            self.assertIsNotNone(reminder.sent_at)

    def test_upcoming_lots_are_visible_but_cannot_receive_bids(self):
        self.login()
        start = (datetime.now(timezone.utc) + timedelta(hours=30)).astimezone(
            ZoneInfo("America/Montevideo")
        )
        self.create_lot(
            "S-02",
            start_mode="scheduled",
            starts_at=start.strftime("%Y-%m-%dT%H:%M"),
        )
        with self.app.app_context():
            auction = Auction.query.one()
            auction_id = auction.id
            user = User(
                username="bidder",
                full_name="Bidder Example",
                email="bidder@example.test",
                phone="099123456",
                shipping_address="18 de Julio 1000",
                city="Montevideo",
                postal_code="11100",
            )
            user.set_password("safe-password")
            db.session.add(user)
            db.session.commit()
            user_id = user.id
        with self.client.session_transaction() as session:
            session["user_id"] = user_id

        self.assertIn(b"PR\xc3\x93XIMAMENTE", self.client.get("/proximas-subastas").data)
        response = self.client.post(
            f"/subasta/{auction_id}/ofertar",
            data={"csrf_token": self.csrf_token(), "amount": "150"},
            follow_redirects=True,
        )
        self.assertIn("todavía no comenzó", response.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(Auction.query.one().current_price, 100)

    def test_bid_page_displays_the_latest_offer(self):
        self.login()
        self.create_lot("B-01")
        with self.app.app_context():
            auction = Auction.query.one()
            auction_id = auction.id
            user = User(
                username="bidder",
                full_name="Bidder Example",
                email="bidder@example.test",
                phone="099123456",
                shipping_address="18 de Julio 1000",
                city="Montevideo",
                postal_code="11100",
            )
            user.set_password("safe-password")
            db.session.add(user)
            other_bidder = User(
                username="otherbidder",
                full_name="Other Bidder",
                email="otherbidder@example.test",
                phone="099123456",
                shipping_address="18 de Julio 1000",
                city="Montevideo",
                postal_code="11100",
            )
            other_bidder.set_password("safe-password")
            db.session.add(other_bidder)
            db.session.commit()
            user_id = user.id
            other_bidder_id = other_bidder.id
        with self.client.session_transaction() as session:
            session["user_id"] = user_id

        too_low = self.client.post(
            f"/subasta/{auction_id}/ofertar",
            data={"csrf_token": self.csrf_token(), "amount": "99"},
            follow_redirects=True,
        )
        self.assertIn(
            "primera oferta no puede ser menor", too_low.get_data(as_text=True)
        )
        self.client.post(
            f"/subasta/{auction_id}/ofertar",
            data={"csrf_token": self.csrf_token(), "amount": "100"},
        )
        with self.app.app_context():
            first_bid_id = Bid.query.one().id
        with self.client.session_transaction() as session:
            session["user_id"] = other_bidder_id
        offer_page = self.client.get(f"/subasta/{auction_id}").get_data(as_text=True)
        self.assertIn("Ofertar $U 150.00", offer_page)
        self.assertIn('class="btn btn-auction btn-lg rounded-pill w-100 mt-3" type="submit">Ofertar', offer_page)
        self.assertNotIn('name="amount"', offer_page)
        stale = self.client.post(
            f"/subasta/{auction_id}/ofertar",
            data={"csrf_token": self.csrf_token(), "amount": "149"},
            follow_redirects=True,
        )
        self.assertIn("La oferta cambió", stale.get_data(as_text=True))
        self.client.post(
            f"/subasta/{auction_id}/ofertar",
            data={"csrf_token": self.csrf_token(), "expected_bid_id": str(first_bid_id), "amount": "9999"},
        )
        self.assertEqual(self.bid_notification.call_count, 2)
        self.assertIn("Oferta: $U 150.00", self.bid_notification.call_args.args[1])
        with self.client.session_transaction() as session:
            session["user_id"] = user_id
        detail = self.client.get(f"/subasta/{auction_id}")
        self.assertIn(b"OFERTA ACTUAL", detail.data)
        self.assertIn(b"$U 150.00", detail.data)
        self.assertIn(b"Ofertar $U 200.00", detail.data)
        self.assertIn(b"data-auction-countdown", detail.data)
        self.assertIn(b"data-bid-form", detail.data)
        self.assertIn(b"auction-countdown.js", detail.data)
        self.assertIn("Superaron tu oferta", detail.get_data(as_text=True))
        self.assertNotIn("Últimas ofertas", detail.get_data(as_text=True))
        self.assertNotIn("otherbidder", detail.get_data(as_text=True))

    def test_automatic_bid_rejects_outdated_bid_and_applies_tiers(self):
        self.login()
        self.create_lot("AUTO-TIERS")
        with self.app.app_context():
            auction_id = Auction.query.one().id
        first_id = self.login_user("tier-first")
        second_id = self.login_user("tier-second")
        for price, increment in ((Decimal("499.99"), Decimal("50")),
                                 (Decimal("500"), Decimal("50")),
                                 (Decimal("500.01"), Decimal("100")),
                                 (Decimal("2000"), Decimal("100")),
                                 (Decimal("2000.01"), Decimal("500")),
                                 (Decimal("10000"), Decimal("500")),
                                 (Decimal("10000.01"), Decimal("1000"))):
            with self.subTest(price=price):
                with self.app.app_context():
                    AuctionOutbidNotification.query.delete()
                    Bid.query.delete()
                    auction = db.session.get(Auction, auction_id)
                    auction.current_price = price
                    old_bid = Bid(amount=price, auction=auction, user_id=first_id)
                    db.session.add(old_bid)
                    db.session.commit()
                    old_bid_id = old_bid.id
                with self.client.session_transaction() as session:
                    session["user_id"] = second_id
                response = self.client.post(
                    f"/subasta/{auction_id}/ofertar",
                    data={"csrf_token": self.csrf_token(), "expected_bid_id": str(old_bid_id)},
                    follow_redirects=True,
                )
                self.assertIn("Oferta registrada", response.get_data(as_text=True))
                with self.app.app_context():
                    self.assertEqual(db.session.get(Auction, auction_id).current_price, price + increment)
                    self.assertEqual(AuctionOutbidNotification.query.count(), 1)
                with self.client.session_transaction() as session:
                    session["user_id"] = first_id
                response = self.client.post(
                    f"/subasta/{auction_id}/ofertar",
                    data={"csrf_token": self.csrf_token(), "expected_bid_id": str(old_bid_id)},
                    follow_redirects=True,
                )
                self.assertIn("La oferta cambió", response.get_data(as_text=True))
                with self.app.app_context():
                    self.assertEqual(Bid.query.count(), 2)

    def test_automatic_bid_shows_unit_total_and_limits_maximum_amount(self):
        self.login()
        self.create_lot("AUTO-UNIT")
        with self.app.app_context():
            auction = Auction.query.one()
            auction_id = auction.id
            auction.current_price = Decimal("9999999999.99")
            old_user = User(username="auto-old", email="auto-old@example.test", password_hash="x")
            db.session.add(old_user)
            db.session.flush()
            db.session.add(Bid(amount=auction.current_price, auction=auction, user_id=old_user.id))
            db.session.commit()
            bid_id = Bid.query.one().id
        self.login_user("auto-new")
        page = self.client.get(f"/subasta/{auction_id}").get_data(as_text=True)
        self.assertIn("por unidad", page)
        self.assertIn("Pagás este precio por cada unidad", page)
        response = self.client.post(
            f"/subasta/{auction_id}/ofertar",
            data={"csrf_token": self.csrf_token(), "expected_bid_id": str(bid_id)},
            follow_redirects=True,
        )
        self.assertIn("importe máximo permitido", response.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(Bid.query.count(), 1)

    def test_bid_succeeds_when_business_notification_fails(self):
        self.login()
        self.create_lot("MAIL-01")
        with self.app.app_context():
            auction_id = Auction.query.one().id
        self.login_user()
        self.bid_notification.side_effect = RuntimeError("SMTP is unavailable")

        response = self.client.post(
            f"/subasta/{auction_id}/ofertar",
            data={"csrf_token": self.csrf_token(), "amount": "100"},
            follow_redirects=True,
        )

        self.assertIn("¡Oferta registrada!", response.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(Bid.query.count(), 1)

    def test_first_bid_can_exceed_base_by_any_amount(self):
        self.login()
        self.create_lot("B-FIRST-01")
        self.login_user()
        with self.app.app_context():
            auction_id = Auction.query.one().id
        response = self.client.post(
            f"/subasta/{auction_id}/ofertar",
            data={"csrf_token": self.csrf_token(), "amount": "123.45"},
            follow_redirects=True,
        )
        self.assertIn("Oferta registrada", response.get_data(as_text=True))
        with self.app.app_context():
            auction = db.session.get(Auction, auction_id)
            self.assertEqual(auction.current_price, Decimal("123.45"))
            self.assertEqual(auction.bid_count, 1)

    def test_outbid_bidder_receives_one_email_with_replacement_offer(self):
        self.login()
        self.create_lot("OUTBID-01")
        with self.app.app_context():
            auction_id = Auction.query.one().id
            bidders = [
                User(
                    username=f"outbidder{index}",
                    full_name=f"Outbidder {index}",
                    email=f"outbidder{index}@example.test",
                    phone="099123456",
                    shipping_address="18 de Julio 1000",
                    city="Montevideo",
                    postal_code="11100",
                )
                for index in range(2)
            ]
            for bidder in bidders:
                bidder.set_password("safe-password")
            db.session.add_all(bidders)
            db.session.commit()
            bidder_ids = [bidder.id for bidder in bidders]

        with self.client.session_transaction() as session:
            session["user_id"] = bidder_ids[0]
        self.client.post(
            f"/subasta/{auction_id}/ofertar",
            data={"csrf_token": self.csrf_token(), "amount": "150"},
        )
        with self.app.app_context():
            first_bid_id = Bid.query.one().id
        with self.client.session_transaction() as session:
            session["user_id"] = bidder_ids[1]
        self.client.post(
            f"/subasta/{auction_id}/ofertar",
            data={"csrf_token": self.csrf_token(), "expected_bid_id": str(first_bid_id)},
        )

        with self.app.app_context():
            notification = AuctionOutbidNotification.query.one()
            self.assertEqual(notification.outbid_bid.bidder.id, bidder_ids[0])
            self.assertEqual(notification.replacement_bid.amount, Decimal("200.00"))
            self.assertIsNone(notification.sent_at)

            with patch("app.auction_reminders.smtplib.SMTP") as smtp_factory:
                mail_server = smtp_factory.return_value.__enter__.return_value
                self.assertEqual(send_due_auction_outbid_notifications(), 1)
                self.assertEqual(send_due_auction_outbid_notifications(), 0)
                self.assertEqual(mail_server.send_message.call_count, 1)
                message = mail_server.send_message.call_args.args[0]
                self.assertEqual(message["To"], "outbidder0@example.test")
                self.assertIn("Superaron tu oferta", message["Subject"])
                self.assertIn("$U 150.00", message.get_content())
                self.assertIn("$U 200.00", message.get_content())
                self.assertIn("participaste en esta subasta de Remate Martínez", message.get_content())
                self.assertIsNotNone(message["Date"])
                self.assertIsNotNone(message["Message-ID"])
                self.assertIn(f"/subasta/{auction_id}", message.get_content())

            self.assertIsNotNone(notification.sent_at)

    def test_outbid_bidder_receives_telegram_message_with_lot_link(self):
        self.login()
        self.create_lot("OUTBID-TELEGRAM")
        with self.app.app_context():
            auction = Auction.query.one()
            auction_id = auction.id
            bidders = [
                User(
                    username=f"telegrambidder{index}",
                    full_name=f"Telegram Bidder {index}",
                    email=f"telegrambidder{index}@example.test",
                    phone="099123456",
                    shipping_address="18 de Julio 1000",
                    city="Montevideo",
                    postal_code="11100",
                    telegram_chat_id="987654321" if index == 0 else None,
                )
                for index in range(2)
            ]
            for bidder in bidders:
                bidder.set_password("safe-password")
            db.session.add_all(bidders)
            db.session.flush()
            first_bid = Bid(amount=Decimal("150"), auction=auction, bidder=bidders[0])
            replacement_bid = Bid(
                amount=Decimal("200"), auction=auction, bidder=bidders[1]
            )
            db.session.add_all([first_bid, replacement_bid])
            db.session.add(
                AuctionOutbidNotification(
                    outbid_bid=first_bid,
                    replacement_bid=replacement_bid,
                )
            )
            db.session.commit()

            self.app.config["TELEGRAM_BOT_TOKEN"] = "test-token"
            with patch("app.auction_reminders.smtplib.SMTP"), patch(
                "app.telegram_notifications.urlopen"
            ) as telegram_urlopen:
                telegram_urlopen.return_value.__enter__.return_value.read.return_value = (
                    b'{"ok":true,"result":{}}'
                )
                self.assertEqual(send_due_auction_outbid_notifications(), 1)

            payload = json.loads(telegram_urlopen.call_args.args[0].data)
            self.assertEqual(payload["chat_id"], "987654321")
            self.assertIn("Su puja ha sido superada", payload["text"])
            self.assertIn("https://remate.example.test/subasta/" + str(auction_id), payload["text"])
            notification = AuctionOutbidNotification.query.one()
            self.assertIsNotNone(notification.sent_at)
            self.assertIsNotNone(notification.telegram_sent_at)

    def test_outbid_telegram_retry_does_not_resend_email(self):
        self.login()
        self.create_lot("OUTBID-TELEGRAM-RETRY")
        with self.app.app_context():
            auction = Auction.query.one()
            bidder = User(
                username="telegram-retry",
                full_name="Telegram Retry",
                email="telegram-retry@example.test",
                phone="099123456",
                shipping_address="18 de Julio 1000",
                city="Montevideo",
                postal_code="11100",
                telegram_chat_id="987654322",
            )
            replacement_bidder = User(
                username="replacement-retry",
                full_name="Replacement Bidder",
                email="replacement-retry@example.test",
            )
            bidder.set_password("safe-password")
            replacement_bidder.set_password("safe-password")
            db.session.add_all([bidder, replacement_bidder])
            db.session.flush()
            outbid_bid = Bid(amount=Decimal("150"), auction=auction, bidder=bidder)
            replacement_bid = Bid(
                amount=Decimal("200"),
                auction=auction,
                bidder=replacement_bidder,
            )
            db.session.add_all([outbid_bid, replacement_bid])
            db.session.add(
                AuctionOutbidNotification(
                    outbid_bid=outbid_bid,
                    replacement_bid=replacement_bid,
                )
            )
            db.session.commit()
            self.app.config["TELEGRAM_BOT_TOKEN"] = "test-token"

            with patch("app.auction_reminders.smtplib.SMTP") as smtp, patch(
                "app.auction_reminders.send_telegram_notification",
                side_effect=[RuntimeError("Telegram unavailable"), None],
            ) as telegram:
                with patch.object(self.app.logger, "exception"):
                    with self.assertRaises(RuntimeError):
                        send_due_auction_outbid_notifications()
                    notification = AuctionOutbidNotification.query.one()
                    self.assertIsNotNone(notification.sent_at)
                    self.assertIsNone(notification.telegram_sent_at)

                    self.assertEqual(send_due_auction_outbid_notifications(), 0)
                    notification = AuctionOutbidNotification.query.one()
                    self.assertIsNotNone(notification.telegram_sent_at)
                self.assertEqual(smtp.call_count, 1)
                self.assertEqual(telegram.call_count, 2)

    def test_outbid_email_is_attempted_immediately_and_retried_if_smtp_fails(self):
        self.login()
        self.create_lot("IMMEDIATE-MAIL")
        first_id = self.login_user("immediate-first")
        second_id = self.login_user("immediate-second")
        with self.app.app_context():
            auction_id = Auction.query.one().id
        with self.client.session_transaction() as session:
            session["user_id"] = first_id
        self.client.post(
            f"/subasta/{auction_id}/ofertar",
            data={"csrf_token": self.csrf_token(), "amount": "150"},
        )
        with self.app.app_context():
            first_bid_id = Bid.query.one().id
        with self.client.session_transaction() as session:
            session["user_id"] = second_id

        with patch(
            "routes.auction.send_due_auction_outbid_notifications",
            wraps=send_due_auction_outbid_notifications,
        ) as send_outbid, patch("app.auction_reminders.smtplib.SMTP") as smtp:
            mail = smtp.return_value.__enter__.return_value
            mail.send_message.side_effect = OSError("temporary SMTP failure")
            response = self.client.post(
                f"/subasta/{auction_id}/ofertar",
                data={"csrf_token": self.csrf_token(), "expected_bid_id": str(first_bid_id)},
                follow_redirects=True,
            )
            self.assertIn("Oferta registrada", response.get_data(as_text=True))
            send_outbid.assert_called_once()
            with self.app.app_context():
                notification = AuctionOutbidNotification.query.one()
                self.assertIsNone(notification.sent_at)
                self.assertEqual(Bid.query.count(), 2)
                mail.send_message.side_effect = None
                self.assertEqual(send_due_auction_outbid_notifications(), 1)
                self.assertEqual(send_due_auction_outbid_notifications(), 0)
                self.assertIsNotNone(db.session.get(AuctionOutbidNotification, notification.id).sent_at)
                self.assertEqual(mail.send_message.call_args.args[0]["To"], "immediate-first@example.test")

    def test_outbid_email_is_sent_immediately_after_bid(self):
        self.login()
        self.create_lot("IMMEDIATE-SUCCESS")
        first_id = self.login_user("instant-first")
        second_id = self.login_user("instant-second")
        with self.app.app_context():
            auction_id = Auction.query.one().id
        with self.client.session_transaction() as session:
            session["user_id"] = first_id
        self.client.post(
            f"/subasta/{auction_id}/ofertar",
            data={"csrf_token": self.csrf_token(), "amount": "150"},
        )
        with self.app.app_context():
            first_bid_id = Bid.query.one().id
        with self.client.session_transaction() as session:
            session["user_id"] = second_id
        with patch(
            "routes.auction.send_due_auction_outbid_notifications",
            wraps=send_due_auction_outbid_notifications,
        ), patch("app.auction_reminders.smtplib.SMTP") as smtp:
            response = self.client.post(
                f"/subasta/{auction_id}/ofertar",
                data={"csrf_token": self.csrf_token(), "expected_bid_id": str(first_bid_id)},
                follow_redirects=True,
            )
            self.assertIn("Oferta registrada", response.get_data(as_text=True))
            message = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
            self.assertEqual(message["To"], "instant-first@example.test")
            self.assertIn("$U 200.00", message.get_content())
        with self.app.app_context():
            self.assertIsNotNone(AuctionOutbidNotification.query.one().sent_at)

    def test_bidder_cannot_bid_again_until_another_user_outbids_them(self):
        self.login()
        self.create_lot("SELF-BID-01")
        with self.app.app_context():
            auction_id = Auction.query.one().id
            bidders = [
                User(
                    username=username,
                    full_name=username,
                    email=f"{username}@example.test",
                    phone="099123456",
                    shipping_address="18 de Julio 1000",
                    city="Montevideo",
                    postal_code="11100",
                )
                for username in ("selfbidder", "challenger")
            ]
            for bidder in bidders:
                bidder.set_password("safe-password")
            db.session.add_all(bidders)
            db.session.commit()
            bidder_ids = [bidder.id for bidder in bidders]
        with self.client.session_transaction() as session:
            session["user_id"] = bidder_ids[0]

        self.client.post(
            f"/subasta/{auction_id}/ofertar",
            data={"csrf_token": self.csrf_token(), "amount": "150"},
        )
        with self.app.app_context():
            first_bid_id = Bid.query.one().id
        blocked_page = self.client.get(f"/subasta/{auction_id}")
        self.assertIn(b"Tu oferta es la m\xc3\xa1s alta", blocked_page.data)
        self.assertNotIn(b"data-bid-form", blocked_page.data)

        blocked_bid = self.client.post(
            f"/subasta/{auction_id}/ofertar",
            data={"csrf_token": self.csrf_token(), "amount": "200"},
            follow_redirects=True,
        )
        self.assertIn(
            "Podés volver a ofertar cuando otro participante la supere",
            blocked_bid.get_data(as_text=True),
        )
        with self.app.app_context():
            self.assertEqual(Bid.query.count(), 1)

        with self.client.session_transaction() as session:
            session["user_id"] = bidder_ids[1]
        self.client.post(
            f"/subasta/{auction_id}/ofertar",
            data={"csrf_token": self.csrf_token(), "expected_bid_id": str(first_bid_id)},
        )
        with self.app.app_context():
            second_bid_id = Bid.query.order_by(Bid.id.desc()).first().id
        with self.client.session_transaction() as session:
            session["user_id"] = bidder_ids[0]
        allowed_bid = self.client.post(
            f"/subasta/{auction_id}/ofertar",
            data={"csrf_token": self.csrf_token(), "expected_bid_id": str(second_bid_id)},
            follow_redirects=True,
        )
        self.assertIn("¡Oferta registrada!", allowed_bid.get_data(as_text=True))

        with self.app.app_context():
            self.assertEqual(Bid.query.count(), 3)
            self.assertEqual(AuctionOutbidNotification.query.count(), 2)

    def test_outbid_user_can_bid_with_postgresql_timezone_aware_dates(self):
        self.login()
        self.create_lot("AWARE-BID")
        first_id = self.login_user("aware-first")
        second_id = self.login_user("aware-second")
        with self.app.app_context():
            auction_id = Auction.query.one().id
        with self.client.session_transaction() as session:
            session["user_id"] = first_id
        self.client.post(
            f"/subasta/{auction_id}/ofertar",
            data={"csrf_token": self.csrf_token(), "amount": "150"},
        )
        with self.app.app_context():
            first_bid_id = Bid.query.one().id
        with self.client.session_transaction() as session:
            session["user_id"] = second_id
        self.client.post(
            f"/subasta/{auction_id}/ofertar",
            data={"csrf_token": self.csrf_token(), "expected_bid_id": str(first_bid_id)},
        )
        with self.app.app_context():
            second_bid_id = Bid.query.order_by(Bid.id.desc()).first().id
        with self.client.session_transaction() as session:
            session["user_id"] = first_id

        def make_dates_aware(auction, context):
            for name in ("starts_at", "closes_at"):
                value = getattr(auction, name)
                if value.tzinfo is None:
                    set_committed_value(auction, name, value.replace(tzinfo=timezone.utc))

        event.listen(Auction, "load", make_dates_aware)
        try:
            response = self.client.post(
                f"/subasta/{auction_id}/ofertar",
                data={"csrf_token": self.csrf_token(), "expected_bid_id": str(second_bid_id)},
                follow_redirects=True,
            )
        finally:
            event.remove(Auction, "load", make_dates_aware)
        self.assertIn("Oferta registrada", response.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(db.session.get(Auction, auction_id).current_price, Decimal("250"))
            self.assertEqual(Bid.query.count(), 3)
            self.assertEqual(AuctionOutbidNotification.query.count(), 2)

    def test_bid_increment_tiers_follow_current_price_thresholds(self):
        self.assertEqual(minimum_bid_increment(Decimal("500")), Decimal("50"))
        self.assertEqual(minimum_bid_increment(Decimal("500.01")), Decimal("100"))
        self.assertEqual(minimum_bid_increment(Decimal("2000")), Decimal("100"))
        self.assertEqual(minimum_bid_increment(Decimal("2000.01")), Decimal("500"))
        self.assertEqual(minimum_bid_increment(Decimal("10000")), Decimal("500"))
        self.assertEqual(minimum_bid_increment(Decimal("10000.01")), Decimal("1000"))

    def test_usd_bid_increment_is_always_fifty(self):
        for current_price in (
            Decimal("10"),
            Decimal("500"),
            Decimal("5000"),
            Decimal("100000"),
        ):
            with self.subTest(current_price=current_price):
                self.assertEqual(
                    minimum_bid_increment(current_price, "USD"),
                    Decimal("50"),
                )

    def test_second_usd_bid_uses_fixed_fifty_dollar_increment(self):
        self.login()
        self.create_lot(
            "USD-STEP",
            currency="USD",
            starting_price="1000",
            sale_mode="lot",
            quantity="1",
        )
        with self.app.app_context():
            auction_id = Auction.query.one().id
        self.login_user("usd-first")
        self.client.post(
            f"/subasta/{auction_id}/ofertar",
            data={"csrf_token": self.csrf_token()},
        )
        with self.app.app_context():
            auction = db.session.get(Auction, auction_id)
            first_bid = Bid.query.one()
            self.assertEqual(auction.current_price, Decimal("1000.00"))
            self.assertEqual(first_bid.amount, Decimal("1000.00"))
            first_bid_id = first_bid.id
        self.login_user("usd-second")
        self.client.post(
            f"/subasta/{auction_id}/ofertar",
            data={
                "csrf_token": self.csrf_token(),
                "expected_bid_id": str(first_bid_id),
            },
        )
        with self.app.app_context():
            auction = db.session.get(Auction, auction_id)
            self.assertEqual(auction.current_price, Decimal("1050.00"))

    def test_registered_user_can_toggle_favorites_and_see_them_on_home(self):
        self.login()
        self.create_lot("FAV-01")
        with self.app.app_context():
            auction_id = Auction.query.one().id
        user_id = self.login_user()

        response = self.client.post(
            f"/subasta/{auction_id}/favorito",
            data={
                "csrf_token": self.csrf_token(),
                "return_to": "/",
            },
            follow_redirects=True,
        )
        page = response.get_data(as_text=True)
        self.assertIn("Tus artículos favoritos", page)
        self.assertIn("Artículo FAV-01", page)
        with self.app.app_context():
            self.assertEqual(
                AuctionFavorite.query.filter_by(
                    user_id=user_id, auction_id=auction_id
                ).count(),
                1,
            )

        self.client.post(
            f"/subasta/{auction_id}/favorito",
            data={
                "csrf_token": self.csrf_token(),
                "return_to": "/",
            },
        )
        with self.app.app_context():
            self.assertEqual(AuctionFavorite.query.count(), 0)

    def test_home_shows_eight_most_recently_viewed_articles_from_browser_session(self):
        self.login()
        for index in range(9):
            self.create_lot(f"VIEW-{index}")
        with self.app.app_context():
            auction_ids = [
                auction.id
                for auction in Auction.query.order_by(Auction.id.asc()).all()
            ]

        for auction_id in auction_ids:
            self.client.get(f"/subasta/{auction_id}")

        page = self.client.get("/").get_data(as_text=True)
        self.assertIn("Últimos artículos vistos", page)
        self.assertNotIn("Artículo VIEW-0", page)
        for index in range(1, 9):
            self.assertIn(f"Artículo VIEW-{index}", page)

    def test_successful_bid_shows_same_group_recommendations(self):
        self.login()
        self.create_lot("REL-01")
        self.create_lot("REL-02")
        self.create_lot("REL-03")
        self.create_lot("OTHER-01", group_name="Otro grupo")
        self.create_lot("OTHER-02", group_name="Otro grupo")
        with self.app.app_context():
            target = Auction.query.filter_by(lot_number="REL-01").one()
            target_id = target.id
        self.login_user()

        response = self.client.post(
            f"/subasta/{target_id}/ofertar",
            data={"csrf_token": self.csrf_token(), "amount": "150"},
            follow_redirects=True,
        )
        page = response.get_data(as_text=True)
        self.assertIn("Artículos relacionados", page)
        related_start = page.index(
            '<section class="mt-5" aria-labelledby="related-auctions-title">'
        )
        related_page = page[related_start:]
        self.assertIn("Artículo REL-02", related_page)
        self.assertIn("Artículo REL-03", related_page)
        self.assertIn("Artículo OTHER-01", related_page)
        self.assertNotIn("Artículo REL-01", related_page)

    def test_closing_reminder_emails_each_bidder_once_inside_30_minute_window(self):
        now = datetime.now(timezone.utc)
        with self.app.app_context():
            group = AuctionGroup(name="Cierre")
            in_window = Auction(
                title="Lote con cierre próximo",
                description="Descripción",
                lot_number="CLOSE-01",
                starting_price=Decimal("100"),
                current_price=Decimal("150"),
                commission_percent=Decimal("20"),
                quantity=1,
                sale_mode="lot",
                group_name=group.name,
                sales_group=group,
                starts_at=(now - timedelta(hours=1)).replace(tzinfo=None),
                closes_at=(now + timedelta(minutes=27)).replace(tzinfo=None),
            )
            outside_window = Auction(
                title="Lote fuera de ventana",
                description="Descripción",
                lot_number="CLOSE-02",
                starting_price=Decimal("100"),
                current_price=Decimal("150"),
                commission_percent=Decimal("20"),
                quantity=1,
                sale_mode="lot",
                group_name=group.name,
                sales_group=group,
                starts_at=(now - timedelta(hours=1)).replace(tzinfo=None),
                closes_at=(now + timedelta(minutes=31)).replace(tzinfo=None),
            )
            bidders = [
                User(username=f"closer{index}", email=f"closer{index}@example.test")
                for index in range(3)
            ]
            for bidder in bidders:
                bidder.set_password("safe-password")
            db.session.add_all([in_window, outside_window, *bidders])
            db.session.flush()
            db.session.add_all(
                [
                    Bid(amount=Decimal("150"), auction=in_window, bidder=bidders[0]),
                    Bid(amount=Decimal("200"), auction=in_window, bidder=bidders[0]),
                    Bid(amount=Decimal("150"), auction=in_window, bidder=bidders[1]),
                    Bid(amount=Decimal("150"), auction=outside_window, bidder=bidders[2]),
                ]
            )
            db.session.commit()

            with patch("app.auction_reminders.smtplib.SMTP") as smtp_factory:
                mail_server = smtp_factory.return_value.__enter__.return_value
                self.assertEqual(
                    send_due_auction_closing_reminders(now=now),
                    2,
                )
                self.assertEqual(
                    send_due_auction_closing_reminders(now=now),
                    0,
                )
                self.assertEqual(mail_server.send_message.call_count, 2)
                messages = [
                    call.args[0]
                    for call in mail_server.send_message.call_args_list
                ]
                self.assertEqual(
                    {message["To"] for message in messages},
                    {"closer0@example.test", "closer1@example.test"},
                )
                self.assertTrue(
                    all("Quedan 30 minutos" in message["Subject"] for message in messages)
                )
                self.assertTrue(
                    all("subasta/1" in message.get_content() for message in messages)
                )
            self.assertEqual(AuctionClosingReminder.query.count(), 2)

    def test_account_shows_wins_and_records_pending_payment_including_commission(self):
        self.login()
        self.create_lot("P-01")
        with self.app.app_context():
            auction = Auction.query.one()
            auction_id = auction.id
            auction.closes_at = datetime.now(timezone.utc) - timedelta(minutes=1)
            auction.current_price = 150
            user = User(
                username="winner",
                full_name="Winning Bidder",
                email="winner@example.test",
                phone="099123456",
                shipping_address="18 de Julio 1000",
                city="Montevideo",
                postal_code="11100",
            )
            user.set_password("safe-password")
            db.session.add(user)
            db.session.flush()
            db.session.add(Bid(amount=150, auction=auction, bidder=user))
            db.session.commit()
            user_id = user.id

        with self.client.session_transaction() as session:
            session["user_id"] = user_id

        dashboard = self.client.get("/cuenta")
        self.assertIn(b"Subastas que gan\xc3\xa9", dashboard.data)
        self.assertIn(b"Art\xc3\xadculo P-01", dashboard.data)
        self.assertIn("Elegí cuántas unidades llevás (hasta 3)".encode(), dashboard.data)
        self.assertNotIn(b"$U 540.00", dashboard.data)

        payment_url = f"/cuenta/subasta/{auction_id}/pagar"
        choose_page = self.client.get(payment_url)
        self.assertIn(b'name="units"', choose_page.data)
        self.assertNotIn(b"Transferencia bancaria", choose_page.data)
        for units in ("", "0", "4", "1.5"):
            response = self.client.post(
                payment_url,
                data={"csrf_token": self.csrf_token(), "method": "prex", "units": units},
            )
            self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            self.assertEqual(AuctionPayment.query.count(), 0)

        payment_page = self.client.get(f"{payment_url}?units=2")
        self.assertNotIn(b"Tarjeta de cr\xc3\xa9dito o d\xc3\xa9bito", payment_page.data)
        self.assertIn(b"Transferencia bancaria", payment_page.data)
        self.assertIn(b"001901236", payment_page.data)
        self.assertIn(b"JUAN MARTINEZ", payment_page.data)
        self.assertIn(b"1224579", payment_page.data)
        self.assertIn(b"$U 360.00", payment_page.data)
        self.assertIn("deberás completar la transferencia", payment_page.get_data(as_text=True))

        response = self.client.post(
            f"/cuenta/subasta/{auction_id}/pagar",
            data={
                "csrf_token": self.csrf_token(),
                "method": "brou_transfer",
                "units": "2",
            },
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["Location"], "https://www.ebanking.brou.com.uy/frontend/")
        with self.app.app_context():
            payment = AuctionPayment.query.one()
            self.assertEqual(payment.method, "brou_transfer")
            self.assertEqual(payment.status, "pending")
            self.assertEqual((payment.amount, payment.units), (Decimal("360.00"), 2))
        self.purchase_notification.assert_called_once()
        self.assertIn(
            "Unidades: 2 de 3\nTotal: $U 360.00",
            self.purchase_notification.call_args.args[1],
        )

        response = self.client.post(
            f"/cuenta/subasta/{auction_id}/pagar",
            data={"csrf_token": self.csrf_token(), "method": "prex", "units": "3"},
        )
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["Location"], "https://www.prex.com.uy/")
        with self.app.app_context():
            payment = AuctionPayment.query.one()
            self.assertEqual(payment.method, "prex")
            self.assertEqual(payment.status, "pending")
            self.assertEqual((payment.amount, payment.units), (Decimal("540.00"), 3))
        # A new quantity changes the amount, so the business is told again.
        self.assertEqual(self.purchase_notification.call_count, 2)

        response = self.client.post(
            f"/cuenta/subasta/{auction_id}/pagar",
            data={"csrf_token": self.csrf_token(), "method": "https://evil.example/", "units": "3"},
        )
        self.assertNotEqual(response.headers.get("Location"), "https://evil.example/")
        with self.app.app_context():
            self.assertEqual(AuctionPayment.query.one().method, "prex")

        response = self.client.post(
            f"/cuenta/subasta/{auction_id}/pagar", data={"method": "brou_transfer"}
        )
        self.assertEqual(response.status_code, 400)
        self.login_user("payment-not-winner")
        response = self.client.post(
            f"/cuenta/subasta/{auction_id}/pagar",
            data={"csrf_token": self.csrf_token(), "method": "brou_transfer"},
        )
        self.assertEqual(response.status_code, 403)
        with self.app.app_context():
            self.assertEqual(AuctionPayment.query.one().method, "prex")

    def test_profile_is_required_to_bid_and_can_be_completed_from_account(self):
        self.login()
        self.create_lot("PROFILE-01")
        with self.app.app_context():
            auction = Auction.query.one()
            auction_id = auction.id
            user = User(username="incomplete", email="incomplete@example.test")
            user.set_password("safe-password")
            db.session.add(user)
            db.session.commit()
            user_id = user.id
        with self.client.session_transaction() as session:
            session["user_id"] = user_id

        response = self.client.post(
            f"/subasta/{auction_id}/ofertar",
            data={"csrf_token": self.csrf_token(), "amount": "150"},
            follow_redirects=True,
        )
        self.assertIn("Completá tus datos", response.get_data(as_text=True))
        self.assertIn("Dirección de envío", response.get_data(as_text=True))
        profile_response = self.client.post(
            "/cuenta/perfil",
            data={
                "csrf_token": self.csrf_token(),
                "full_name": "Complete Example",
                "email": "incomplete@example.test",
                "phone": "099123456",
                "shipping_address": "18 de Julio 1000",
                "city": "Montevideo",
                "postal_code": "11100",
            },
            follow_redirects=True,
        )
        self.assertIn("actualizaron correctamente", profile_response.get_data(as_text=True))
        with self.app.app_context():
            self.assertTrue(User.query.one().profile_complete)

    @patch("routes.auth.smtplib.SMTP")
    def test_registration_collects_shipping_profile(self, smtp):
        response = self.client.post(
            "/auth/registro",
            data={
                "csrf_token": self.csrf_token(),
                "username": "newuser",
                "full_name": "New User",
                "email": "new@example.test",
                "phone": "099123456",
                "shipping_address": "18 de Julio 1000",
                "city": "Montevideo",
                "postal_code": "11100",
                "password": "safe-password",
            },
            follow_redirects=True,
        )
        self.assertIn("Confirmá tu correo", response.get_data(as_text=True))
        with self.app.app_context():
            user = User.query.one()
            self.assertTrue(user.profile_complete)
            self.assertEqual(user.city, "Montevideo")
            self.assertFalse(user.email_verified)
            self.assertFalse(user.identity_approved)


if __name__ == "__main__":
    unittest.main()
