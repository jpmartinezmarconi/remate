from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
import importlib
import smtplib
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text

from app import create_app
from app.database import db
from models.auction import Auction
from models.auction_group import AuctionGroup
from models.auction_payment import AuctionPayment
from models.bid import Bid
from models.user import User


class LinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.links.append(dict(attrs).get("href", ""))


class VerificationConfig:
    TESTING = True
    SECRET_KEY = "verification-test-key"
    PRIVATE_AREA_PASSWORD = "private-test-password"
    SMTP_HOST = "smtp.example.test"
    SMTP_PORT = 587
    SMTP_USERNAME = "sender@example.test"
    SMTP_PASSWORD = "smtp-password"
    SMTP_FROM_EMAIL = "sender@example.test"
    PUBLIC_BASE_URL = "https://remate.example.test"
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    SQLALCHEMY_TRACK_MODIFICATIONS = False


class RegistrationVerificationTest(unittest.TestCase):
    def setUp(self):
        self.app = create_app(VerificationConfig)
        self.client = self.app.test_client()
        with self.app.app_context():
            db.create_all()
        self.client.get("/auth/registro")

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()

    def csrf(self):
        with self.client.session_transaction() as session:
            return session["csrf_token"]

    def register(self):
        return self.client.post("/auth/registro", data={
            "csrf_token": self.csrf(), "username": "cliente",
            "full_name": "Nombre Cliente", "email": "cliente@example.test",
            "phone": "099123456", "shipping_address": "Calle 123",
            "city": "Montevideo", "postal_code": "11100", "password": "password123",
        }, follow_redirects=True)

    def login(self):
        return self.client.post("/auth/ingresar", data={
            "csrf_token": self.csrf(), "identity": "cliente", "password": "password123",
        }, follow_redirects=True)

    def verification_path(self, smtp):
        message = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
        url = next(line for line in message.get_content().splitlines() if line.startswith("https://"))
        self.assertEqual(message["To"], "cliente@example.test")
        return urlsplit(url).path

    @patch("routes.auth.smtplib.SMTP")
    def test_registration_verification_whatsapp_and_manual_approval(self, smtp):
        response = self.register()
        self.assertIn("Confirmá tu correo", response.get_data(as_text=True))
        path = self.verification_path(smtp)
        self.login()
        with self.client.session_transaction() as session:
            self.assertNotIn("user_id", session)
        self.assertEqual(smtp.call_count, 1)

        page = self.client.get(path)
        self.assertEqual(page.headers["Referrer-Policy"], "no-referrer")
        self.assertNotIn("GTM-5MZNPK2F", page.get_data(as_text=True))
        with self.app.app_context():
            self.assertFalse(User.query.one().email_verified)
        self.assertEqual(self.client.post(path).status_code, 400)
        verified = self.client.post(path, data={"csrf_token": self.csrf()})
        html = verified.get_data(as_text=True)
        self.assertIn("Correo confirmado", html)
        self.assertIn("Adjuntá la foto", html)
        parser = LinkParser()
        parser.feed(html)
        whatsapp_url = next(
            link for link in parser.links if link.startswith("https://wa.me/59896164645?")
        )
        parsed_url = urlsplit(whatsapp_url)
        self.assertEqual(parsed_url.path, "/59896164645")
        message = parse_qs(parsed_url.query)["text"][0]
        for value in ("Nombre Cliente", "cliente", "099123456", "cliente@example.test"):
            self.assertIn(value, message)
        self.assertIn("no es válido", self.client.get(path, follow_redirects=True).get_data(as_text=True))

        self.login()
        with self.app.app_context():
            user = User.query.one()
            user_id = user.id
            group = AuctionGroup(name="Prueba")
            auction = Auction(
                title="Lote", description="Descripción", sales_group=group,
                starting_price=100, starts_at=datetime.now(timezone.utc) - timedelta(hours=1),
                closes_at=datetime.now(timezone.utc) + timedelta(hours=1),
            )
            db.session.add(auction)
            db.session.commit()
            auction_id = auction.id
        blocked_bid = self.client.post(f"/subasta/{auction_id}/ofertar", data={
            "csrf_token": self.csrf(), "amount": "100",
        }, follow_redirects=True)
        self.assertIn("esperá la revisión", blocked_bid.get_data(as_text=True))
        blocked_payment = self.client.post(f"/cuenta/subasta/{auction_id}/pagar", data={
            "csrf_token": self.csrf(), "method": "brou_transfer",
        })
        self.assertEqual(blocked_payment.location, "/cuenta")
        with self.app.app_context():
            self.assertEqual(Bid.query.count(), 0)

        unauthorized = self.client.post(f"/area-privada/clientes/{user_id}/aprobar-identidad", data={
            "csrf_token": self.csrf(),
        })
        self.assertIn("/area-privada", unauthorized.location)
        self.client.post("/area-privada", data={
            "csrf_token": self.csrf(), "password": "private-test-password",
        })
        self.client.post(f"/area-privada/clientes/{user_id}/aprobar-identidad", data={
            "csrf_token": self.csrf(),
        })
        with self.app.app_context():
            self.assertTrue(db.session.get(User, user_id).identity_approved)
        with patch("routes.auction.send_business_notification"):
            self.client.post(f"/subasta/{auction_id}/ofertar", data={
                "csrf_token": self.csrf(), "amount": "100",
            })
        with self.app.app_context():
            self.assertEqual(Bid.query.count(), 1)

    @patch("routes.auth.smtplib.SMTP")
    def test_failed_email_can_be_resent_and_old_link_expires(self, smtp):
        smtp.side_effect = smtplib.SMTPException("failure")
        self.assertIn("No se pudo enviar", self.register().get_data(as_text=True))
        smtp.side_effect = None
        self.assertIn("Confirmá tu correo", self.login().get_data(as_text=True))
        path = self.verification_path(smtp)
        with patch("routes.auth.EMAIL_VERIFICATION_MAX_AGE", -1):
            self.assertIn("ya venció", self.client.get(path, follow_redirects=True).get_data(as_text=True))
        with self.app.app_context():
            self.assertFalse(User.query.one().email_verified)

    @patch("routes.auth.smtplib.SMTP")
    def test_email_change_requires_reverification(self, smtp):
        self.register()
        path = self.verification_path(smtp)
        self.client.get(path)
        self.client.post(path, data={"csrf_token": self.csrf()})
        self.login()
        response = self.client.post("/cuenta/perfil", data={
            "csrf_token": self.csrf(), "full_name": "Nombre Cliente",
            "email": "nuevo@example.test", "phone": "099123456",
            "shipping_address": "Calle 123", "city": "Montevideo", "postal_code": "11100",
        }, follow_redirects=True)
        self.assertIn("Confirmá tu correo", response.get_data(as_text=True))
        with self.app.app_context():
            user = User.query.one()
            self.assertFalse(user.email_verified)
            self.assertEqual(user.email, "nuevo@example.test")
        self.assertEqual(smtp.return_value.__enter__.return_value.send_message.call_args.args[0]["To"], "nuevo@example.test")
        self.assertIn("no es válido", self.client.get(path, follow_redirects=True).get_data(as_text=True))
        with self.client.session_transaction() as session:
            self.assertNotIn("user_id", session)

    @patch("routes.auth.smtplib.SMTP")
    def test_unverified_customer_cannot_be_approved(self, smtp):
        self.register()
        with self.app.app_context():
            user_id = User.query.one().id
        self.client.post("/area-privada", data={
            "csrf_token": self.csrf(), "password": "private-test-password",
        })
        response = self.client.post(f"/area-privada/clientes/{user_id}/aprobar-identidad", data={
            "csrf_token": self.csrf(),
        }, follow_redirects=True)
        self.assertIn("debe confirmar su correo", response.get_data(as_text=True))
        with self.app.app_context():
            self.assertFalse(db.session.get(User, user_id).identity_approved)

    @patch("routes.auth.smtplib.SMTP")
    def test_pending_verifications_are_visible_in_private_area(self, smtp):
        self.register()
        path = self.verification_path(smtp)
        self.assertEqual(self.client.get("/area-privada/clientes").status_code, 302)
        self.client.post("/area-privada", data={
            "csrf_token": self.csrf(), "password": "private-test-password",
        })
        dashboard = self.client.get("/area-privada/panel").get_data(as_text=True)
        self.assertIn("Verificaciones pendientes (1)", dashboard)
        page = self.client.get("/area-privada/clientes").get_data(as_text=True)
        pending_section = page.split('id="verificaciones-pendientes"', 1)[1].split("</section>", 1)[0]
        self.assertIn("Nombre Cliente", pending_section)
        self.assertIn("Correo pendiente de confirmación", pending_section)
        self.assertNotIn("Aprobar identidad", pending_section)

        self.client.get(path)
        self.client.post(path, data={"csrf_token": self.csrf()})
        page = self.client.get("/area-privada/clientes").get_data(as_text=True)
        pending_section = page.split('id="verificaciones-pendientes"', 1)[1].split("</section>", 1)[0]
        self.assertIn("Documento pendiente de revisión", pending_section)
        self.assertIn("Aprobar identidad", pending_section)
        with self.app.app_context():
            user_id = User.query.one().id
        self.client.post(f"/area-privada/clientes/{user_id}/aprobar-identidad", data={
            "csrf_token": self.csrf(),
        })
        self.assertIn("Verificaciones pendientes (0)", self.client.get("/area-privada/panel").get_data(as_text=True))
        page = self.client.get("/area-privada/clientes").get_data(as_text=True)
        self.assertIn("No hay verificaciones pendientes", page)

    @patch("routes.auth.smtplib.SMTP")
    def test_denial_and_retry_require_review_before_approval(self, smtp):
        self.register()
        path = self.verification_path(smtp)
        self.client.get(path)
        self.client.post(path, data={"csrf_token": self.csrf()})
        with self.app.app_context():
            user_id = User.query.one().id
        deny_path = f"/area-privada/clientes/{user_id}/denegar-identidad"
        self.assertIn("/area-privada", self.client.post(
            deny_path, data={"csrf_token": self.csrf()}
        ).location)
        self.client.post("/area-privada", data={
            "csrf_token": self.csrf(), "password": "private-test-password",
        })
        self.assertEqual(self.client.post(deny_path).status_code, 400)
        page = self.client.get("/area-privada/clientes").get_data(as_text=True)
        self.assertIn("Denegar identidad", page)
        self.client.post(deny_path, data={"csrf_token": self.csrf()})
        with self.app.app_context():
            user = db.session.get(User, user_id)
            self.assertTrue(user.identity_denied)
            self.assertFalse(user.identity_approved)
        page = self.client.get("/area-privada/clientes").get_data(as_text=True)
        self.assertIn("Denegada · espera nueva solicitud", page)
        self.assertIn("No hay verificaciones pendientes", page)
        self.assertIn("Verificaciones pendientes (0)", self.client.get("/area-privada/panel").get_data(as_text=True))
        denied_approval = self.client.post(
            f"/area-privada/clientes/{user_id}/aprobar-identidad",
            data={"csrf_token": self.csrf()}, follow_redirects=True,
        )
        self.assertIn("debe solicitar una nueva revisión", denied_approval.get_data(as_text=True))

        customer = self.app.test_client()
        customer.get("/auth/ingresar")
        with customer.session_transaction() as session:
            token = session["csrf_token"]
        customer.post("/auth/ingresar", data={
            "csrf_token": token, "identity": "cliente", "password": "password123",
        })
        account = customer.get("/cuenta").get_data(as_text=True)
        self.assertIn("Tu verificación de identidad fue denegada", account)
        with customer.session_transaction() as session:
            token = session["csrf_token"]
        self.assertEqual(customer.post("/cuenta/identidad/solicitar-revision").status_code, 400)
        self.assertEqual(customer.post("/subasta/1/ofertar", data={
            "csrf_token": token, "amount": "100",
        }).location, "/cuenta")
        self.assertEqual(customer.post("/cuenta/subasta/1/pagar", data={
            "csrf_token": token,
        }).location, "/cuenta")
        response = customer.post("/cuenta/identidad/solicitar-revision", data={
            "csrf_token": token,
        }, follow_redirects=True)
        self.assertIn("Solicitaste una nueva revisión", response.get_data(as_text=True))
        self.assertIn("Verificaciones pendientes (1)", self.client.get("/area-privada/panel").get_data(as_text=True))
        self.client.post(f"/area-privada/clientes/{user_id}/aprobar-identidad", data={
            "csrf_token": self.csrf(),
        })
        self.client.post(deny_path, data={"csrf_token": self.csrf()})
        with self.app.app_context():
            user = db.session.get(User, user_id)
            self.assertTrue(user.identity_approved)
            self.assertFalse(user.identity_denied)

    def test_administrator_can_block_and_restore_an_approved_customer(self):
        now = datetime.now(timezone.utc)
        with self.app.app_context():
            customer = User(
                username="cliente", full_name="Cliente", email="cliente@example.test",
                phone="099123456", shipping_address="Calle 123",
                city="Montevideo", postal_code="11100",
            )
            customer.set_password("password123")
            other_customer = User(username="otro", email="otro@example.test")
            other_customer.set_password("password123")
            group = AuctionGroup(name="Prueba de bloqueo")
            active = Auction(
                title="Lote activo", description="Descripción", sales_group=group,
                starting_price=100, starts_at=now - timedelta(hours=1),
                closes_at=now + timedelta(hours=1),
            )
            closed = Auction(
                title="Lote ganado", description="Descripción", sales_group=group,
                starting_price=100, starts_at=now - timedelta(days=2),
                closes_at=now - timedelta(days=1),
            )
            db.session.add_all([customer, other_customer, active, closed, Bid(amount=100, auction=closed, bidder=customer)])
            db.session.commit()
            user_id, other_id, active_id, closed_id = customer.id, other_customer.id, active.id, closed.id

        block_url = f"/area-privada/clientes/{user_id}/bloquear-compras"
        unblock_url = f"/area-privada/clientes/{user_id}/habilitar-compras"
        self.assertIn("/area-privada", self.client.post(
            block_url, data={"csrf_token": self.csrf(), "reason": "motivo"}
        ).location)
        self.client.post("/area-privada", data={
            "csrf_token": self.csrf(), "password": "private-test-password",
        })
        self.assertEqual(self.client.post(block_url, data={"reason": "motivo"}).status_code, 400)
        for invalid in ("  ", "x" * 1001, "x\x00y"):
            response = self.client.post(block_url, data={
                "csrf_token": self.csrf(), "reason": invalid,
            }, follow_redirects=True)
            self.assertIn("Ingresá un motivo", response.get_data(as_text=True))
        with self.app.app_context():
            self.assertIsNone(db.session.get(User, user_id).purchase_block_reason)

        customer_client = self.app.test_client()
        customer_client.get("/auth/ingresar")
        with customer_client.session_transaction() as session:
            customer_token = session["csrf_token"]
        customer_client.post("/auth/ingresar", data={
            "csrf_token": customer_token, "identity": "cliente", "password": "password123",
        })
        customer_client.get("/cuenta")
        with customer_client.session_transaction() as session:
            customer_token = session["csrf_token"]

        reason = "Revisión pendiente <script>alert(1)</script>"
        self.client.post(block_url, data={"csrf_token": self.csrf(), "reason": reason})
        admin_page = self.client.get("/area-privada/clientes").get_data(as_text=True)
        self.assertIn("Compras bloqueadas", admin_page)
        self.assertIn("Habilitar compras", admin_page)
        with self.app.app_context():
            self.assertIsNone(db.session.get(User, other_id).purchase_block_reason)
        page = customer_client.get("/cuenta").get_data(as_text=True)
        self.assertIn("Tus ofertas y compras están bloqueadas", page)
        self.assertIn("Revisión pendiente &lt;script&gt;alert(1)&lt;/script&gt;", page)
        self.assertNotIn(reason, page)
        self.assertEqual(customer_client.post(f"/subasta/{active_id}/ofertar", data={
            "csrf_token": customer_token, "amount": "100",
        }).location, "/cuenta")
        payment_url = f"/cuenta/subasta/{closed_id}/pagar"
        self.assertEqual(customer_client.get(payment_url).location, "/cuenta")
        self.assertEqual(customer_client.post(payment_url, data={
            "csrf_token": customer_token, "method": "brou_transfer",
        }).location, "/cuenta")
        with self.app.app_context():
            self.assertEqual(Bid.query.count(), 1)
            self.assertEqual(AuctionPayment.query.count(), 0)

        customer_client.post("/auth/salir", data={"csrf_token": customer_token})
        customer_client.get("/auth/ingresar")
        with customer_client.session_transaction() as session:
            customer_token = session["csrf_token"]
        login = customer_client.post("/auth/ingresar?next=/subastas-activas", data={
            "csrf_token": customer_token, "identity": "cliente", "password": "password123",
        })
        self.assertEqual(login.location, "/cuenta")
        self.assertIn("Revisión pendiente", customer_client.get(login.location).get_data(as_text=True))
        with customer_client.session_transaction() as session:
            customer_token = session["csrf_token"]

        self.client.post(block_url, data={"csrf_token": self.csrf(), "reason": "Motivo actualizado"})
        self.assertIn("Motivo actualizado", customer_client.get("/cuenta").get_data(as_text=True))
        self.assertEqual(self.client.post(unblock_url).status_code, 400)
        self.client.post(unblock_url, data={"csrf_token": self.csrf()})
        with patch("routes.auction.send_business_notification"):
            customer_client.post(f"/subasta/{active_id}/ofertar", data={
                "csrf_token": customer_token, "amount": "100",
            })
        with patch("routes.account.send_business_notification"):
            payment = customer_client.post(payment_url, data={
                "csrf_token": customer_token, "method": "brou_transfer",
            })
        self.assertEqual(payment.status_code, 303)
        with self.app.app_context():
            self.assertIsNone(db.session.get(User, user_id).purchase_block_reason)
            self.assertEqual(Bid.query.count(), 2)
            self.assertEqual(AuctionPayment.query.count(), 1)

    def test_migration_preserves_existing_customers(self):
        migration = importlib.import_module(
            "MiProyecto.migrations.versions.8d4a9f6c2b71_verify_customer_identity"
        )
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as connection:
            connection.execute(text('CREATE TABLE "user" (id INTEGER PRIMARY KEY)'))
            connection.execute(text('INSERT INTO "user" (id) VALUES (1)'))
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()
            row = connection.execute(text(
                'SELECT email_verified, identity_approved FROM "user" WHERE id = 1'
            )).one()
        self.assertEqual(row, (1, 1))

    def test_denial_migration_preserves_existing_verification_states(self):
        migration = importlib.import_module(
            "MiProyecto.migrations.versions.0f72e4b918ca_identity_denial"
        )
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as connection:
            connection.execute(text(
                'CREATE TABLE "user" (id INTEGER PRIMARY KEY, identity_approved BOOLEAN NOT NULL)'
            ))
            connection.execute(text('INSERT INTO "user" VALUES (1, 1), (2, 0)'))
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()
            rows = connection.execute(text(
                'SELECT identity_approved, identity_denied FROM "user" ORDER BY id'
            )).all()
        self.assertEqual(rows, [(1, 0), (0, 0)])

    def test_purchase_block_migration_preserves_existing_accounts(self):
        migration = importlib.import_module(
            "MiProyecto.migrations.versions.51b72fa4c980_customer_purchase_block"
        )
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as connection:
            connection.execute(text('CREATE TABLE "user" (id INTEGER PRIMARY KEY)'))
            connection.execute(text('INSERT INTO "user" VALUES (1)'))
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()
            reason = connection.execute(text(
                'SELECT purchase_block_reason FROM "user" WHERE id = 1'
            )).scalar_one_or_none()
        self.assertIsNone(reason)


if __name__ == "__main__":
    unittest.main()
