from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import unittest
from unittest.mock import patch

from app import create_app
from app.auction_reminders import (
    send_due_auction_completion_notifications,
    send_due_auction_winner_notifications,
)
from app.database import db
from models.auction import Auction
from models.auction_completion_notification import AuctionCompletionNotification
from models.auction_group import AuctionGroup
from models.auction_payment import AuctionPayment
from models.bid import Bid
from models.user import User


class AuctionCompletionConfig:
    TESTING = True
    SECRET_KEY = "test-key"
    CONTACT_EMAIL = "remateonline@yahoo.com"
    SMTP_HOST = "smtp.mail.yahoo.com"
    SMTP_PORT = 587
    SMTP_USERNAME = "remateonline@yahoo.com"
    SMTP_PASSWORD = "application-password"
    SMTP_FROM_EMAIL = "remateonline@yahoo.com"
    TELEGRAM_BOT_TOKEN = "test-token"
    TELEGRAM_NOTIFICATION_CHAT_ID = "123456"
    PUBLIC_BASE_URL = "https://remate.example.test"
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    SQLALCHEMY_TRACK_MODIFICATIONS = False


class AuctionCompletionNotificationTest(unittest.TestCase):
    def setUp(self):
        self.app = create_app(AuctionCompletionConfig)
        with self.app.app_context():
            db.create_all()

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()

    def create_auction(
        self, title, *, closes_at, starts_at=None, bid=None, email="buyer@example.test"
    ):
        with self.app.app_context():
            group = AuctionGroup(name=f"Group {title}")
            auction = Auction(
                title=title,
                description="Auction description",
                starting_price=Decimal("100"),
                current_price=Decimal("100"),
                commission_percent=Decimal("20"),
                quantity=1,
                sale_mode="lot",
                group_name=group.name,
                sales_group=group,
                starts_at=starts_at or closes_at - timedelta(days=1),
                closes_at=closes_at,
            )
            db.session.add(auction)
            if bid:
                bidder = User(
                    username=f"buyer-{title}",
                    full_name="<Buyer>",
                    email=email,
                    phone="099123456",
                    shipping_address="18 de Julio 1000",
                    city="Montevideo",
                    postal_code="11100",
                )
                bidder.set_password("safe-password")
                db.session.add(bidder)
                db.session.flush()
                db.session.add(
                    Bid(amount=Decimal("150"), auction=auction, bidder=bidder)
                )
                if bid == "paid":
                    db.session.add(
                        AuctionPayment(
                            auction=auction,
                            user=bidder,
                            method="brou_transfer",
                            amount=Decimal("180"),
                            status="pending",
                        )
                    )
            db.session.commit()
            return auction.id

    @patch("app.telegram_notifications.urlopen")
    @patch("app.auction_reminders.smtplib.SMTP")
    def test_sends_html_email_and_telegram_once_for_ended_auctions(
        self, smtp, telegram_urlopen
    ):
        telegram_urlopen.return_value.__enter__.return_value.read.return_value = (
            b'{"ok":true,"result":{}}'
        )
        now = datetime.now(timezone.utc)
        self.create_auction("Sin ofertas", closes_at=now - timedelta(minutes=2))
        self.create_auction(
            "Con ganador",
            closes_at=now - timedelta(minutes=1),
            bid="paid",
        )
        self.create_auction("Todavía activa", closes_at=now + timedelta(hours=1))
        self.create_auction(
            "No comenzó",
            starts_at=now + timedelta(hours=1),
            closes_at=now - timedelta(minutes=1),
        )
        mail_server = smtp.return_value.__enter__.return_value

        with self.app.app_context():
            sent = send_due_auction_completion_notifications(now)

        self.assertEqual(sent, {"email": 2, "telegram": 2})
        self.assertEqual(mail_server.send_message.call_count, 2)
        messages = [
            call.args[0] for call in mail_server.send_message.call_args_list
        ]
        no_bid_message = next(
            message for message in messages if "Sin ofertas" in message["Subject"]
        )
        winner_message = next(
            message for message in messages if "Con ganador" in message["Subject"]
        )
        self.assertEqual(no_bid_message["To"], "remateonline@yahoo.com")
        no_bid_plain = no_bid_message.get_body(
            preferencelist=("plain",)
        ).get_content()
        self.assertIn("republicar el lote", no_bid_plain)
        no_bid_html = no_bid_message.get_body(
            preferencelist=("html",)
        ).get_content()
        self.assertIn("No se recibieron ofertas", no_bid_html)
        winner_plain = winner_message.get_body(
            preferencelist=("plain",)
        ).get_content()
        self.assertIn("buyer@example.test", winner_plain)
        self.assertIn("Método de pago: brou transfer (pending)", winner_plain)
        winner_html = winner_message.get_body(preferencelist=("html",)).get_content()
        self.assertIn("&lt;Buyer&gt;", winner_html)
        self.assertNotIn("<Buyer>", winner_html)
        with self.app.app_context():
            self.assertEqual(AuctionCompletionNotification.query.count(), 2)
            self.assertEqual(
                AuctionCompletionNotification.query.filter(
                    AuctionCompletionNotification.telegram_sent_at.isnot(None)
                ).count(),
                2,
            )
        self.assertEqual(telegram_urlopen.call_count, 2)
        telegram_request = telegram_urlopen.call_args.args[0]
        self.assertIn("/bottest-token/sendMessage", telegram_request.full_url)
        telegram_payload = json.loads(telegram_request.data)
        self.assertEqual(telegram_payload["chat_id"], "123456")
        self.assertIn("buyer@example.test", telegram_payload["text"])

        smtp.reset_mock()
        telegram_urlopen.reset_mock()
        with self.app.app_context():
            self.assertEqual(
                send_due_auction_completion_notifications(now),
                {"email": 0, "telegram": 0},
            )
        smtp.assert_not_called()
        telegram_urlopen.assert_not_called()

    @patch("app.telegram_notifications.urlopen")
    @patch("app.auction_reminders.smtplib.SMTP")
    def test_retries_failed_telegram_without_resending_completion_email(
        self, smtp, telegram_urlopen
    ):
        from app.telegram_notifications import TelegramNotificationError

        now = datetime.now(timezone.utc)
        auction_id = self.create_auction(
            "Reintento Telegram",
            closes_at=now - timedelta(minutes=1),
        )
        telegram_urlopen.side_effect = TelegramNotificationError(
            "Telegram API request failed."
        )

        with patch.object(self.app.logger, "exception"), self.app.app_context():
            self.assertEqual(
                send_due_auction_completion_notifications(now),
                {"email": 1, "telegram": 0},
            )
            notification = db.session.get(AuctionCompletionNotification, auction_id)
            self.assertIsNotNone(notification.sent_at)
            self.assertIsNone(notification.telegram_sent_at)

        telegram_urlopen.reset_mock()
        telegram_urlopen.side_effect = None
        telegram_urlopen.return_value.__enter__.return_value.read.return_value = (
            b'{"ok":true,"result":{}}'
        )
        smtp.reset_mock()
        with self.app.app_context():
            self.assertEqual(
                send_due_auction_completion_notifications(now),
                {"email": 0, "telegram": 1},
            )
            notification = db.session.get(AuctionCompletionNotification, auction_id)
            self.assertIsNotNone(notification.telegram_sent_at)

        smtp.assert_not_called()
        telegram_urlopen.assert_called_once()

    def test_rejects_naive_dispatch_time(self):
        with self.app.app_context(), self.assertRaises(ValueError):
            send_due_auction_completion_notifications(datetime.now())

    @patch("app.auction_reminders.smtplib.SMTP")
    def test_sends_winner_email_for_existing_completion_and_only_once(self, smtp):
        now = datetime.now(timezone.utc)
        auction_id = self.create_auction(
            "<Lote ganador>", closes_at=now - timedelta(days=2), bid="paid"
        )
        self.create_auction("Sin ofertas", closes_at=now - timedelta(days=1))
        self.create_auction(
            "Activa", closes_at=now + timedelta(hours=1), bid="paid",
            email="active@example.test",
        )
        in_person_id = self.create_auction(
            "Presencial", closes_at=now - timedelta(days=1), bid="paid",
            email="in-person@example.test",
        )
        with self.app.app_context():
            db.session.get(Auction, in_person_id).is_in_person = True
            lower_bidder = User(
                username="otro",
                email="other@example.test",
            )
            lower_bidder.set_password("safe-password")
            db.session.add(
                Bid(amount=Decimal("125"), auction_id=auction_id, bidder=lower_bidder)
            )
            db.session.add(AuctionCompletionNotification(auction_id=auction_id, sent_at=now))
            db.session.commit()
            self.assertEqual(send_due_auction_winner_notifications(now), 1)
            self.assertIsNotNone(
                db.session.get(AuctionCompletionNotification, auction_id).winner_sent_at
            )
            self.assertEqual(send_due_auction_winner_notifications(now), 0)

        message = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
        self.assertEqual(message["To"], "buyer@example.test")
        self.assertIn("Ganaste", message["Subject"])
        text = message.get_body(("plain",)).get_content()
        self.assertIn("¡Felicitaciones!", text)
        html = message.get_body(("html",)).get_content()
        for body in (text, html):
            for detail in (
                "$U 150.00", "$U 30.00", "$U 180.00",
                "20.00%", "001901236", "JUAN MARTINEZ", "1224579",
                "comprobante de pago", "WhatsApp", "096 164 645",
                "https://wa.me/59896164645",
            ):
                self.assertIn(detail, body)
            self.assertNotIn("ya figura como pagado", body)
            self.assertNotIn("no vuelvas a pagar", body)
        self.assertIn("&lt;Lote ganador&gt;", html)
        self.assertIn("cid:", html)
        self.assertEqual(message.get_body(("html",)).get_content_type(), "text/html")
        logo = next(part for part in message.walk() if part.get_content_type() == "image/png")
        self.assertIn(f"cid:{logo['Content-ID'][1:-1]}", html)
        self.assertTrue(logo.get_content().startswith(b"\x89PNG\r\n\x1a\n"))
        smtp.return_value.__enter__.return_value.send_message.assert_called_once()

    @patch("app.auction_reminders.smtplib.SMTP")
    def test_winner_email_calculates_units_without_mentioning_payment_status(self, smtp):
        now = datetime.now(timezone.utc)
        auction_id = self.create_auction(
            "Venta por unidades", closes_at=now - timedelta(minutes=1), bid="paid"
        )
        with self.app.app_context():
            auction = db.session.get(Auction, auction_id)
            auction.sale_mode = "units"
            auction.quantity = 3
            auction.currency = "USD"
            auction.commission_percent = Decimal("17.50")
            Bid.query.filter_by(auction_id=auction_id).one().amount = Decimal("150.01")
            AuctionPayment.query.filter_by(auction_id=auction_id).one().status = "paid"
            AuctionPayment.query.filter_by(auction_id=auction_id).one().units = 2
            db.session.commit()
            self.assertEqual(send_due_auction_winner_notifications(now), 1)

        message = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
        for part in ("plain", "html"):
            body = message.get_body((part,)).get_content()
            for detail in (
                "US$ 150.01", "2 unidades", "US$ 300.02",
                "17.50%", "US$ 52.50", "US$ 352.52",
                "comprobante de pago", "WhatsApp",
            ):
                self.assertIn(detail, body)
            self.assertNotIn("ya figura como pagado", body)
            self.assertNotIn("no vuelvas a pagar", body)

    @patch("app.auction_reminders.smtplib.SMTP")
    def test_winner_email_asks_for_units_instead_of_charging_all(self, smtp):
        now = datetime.now(timezone.utc)
        auction_id = self.create_auction(
            "Unidades a elegir", closes_at=now - timedelta(minutes=1), bid=True
        )
        with self.app.app_context():
            auction = db.session.get(Auction, auction_id)
            auction.sale_mode = "units"
            auction.quantity = 3
            db.session.commit()
            self.assertEqual(send_due_auction_winner_notifications(now), 1)

        message = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
        for part in ("plain", "html"):
            body = message.get_body((part,)).get_content()
            self.assertIn("hay 3 unidades", body)
            self.assertIn("$U 180.00", body)
            self.assertIn(f"cuenta/subasta/{auction_id}/pagar", body)
            self.assertNotIn("$U 540.00", body)
            self.assertNotIn("Total de la adjudicación", body)

    @patch("app.auction_reminders.smtplib.SMTP")
    def test_failed_winner_email_remains_pending_and_is_retried(self, smtp):
        now = datetime.now(timezone.utc)
        auction_id = self.create_auction(
            "Reintento ganador", closes_at=now - timedelta(minutes=1), bid="paid"
        )
        mail_server = smtp.return_value.__enter__.return_value
        mail_server.send_message.side_effect = OSError("offline")
        with self.app.app_context(), patch.object(self.app.logger, "exception"):
            with self.assertRaises(RuntimeError):
                send_due_auction_winner_notifications(now)
            notification = db.session.get(AuctionCompletionNotification, auction_id)
            self.assertTrue(notification is None or notification.winner_sent_at is None)
            mail_server.send_message.side_effect = None
            self.assertEqual(send_due_auction_winner_notifications(now), 1)
            self.assertEqual(send_due_auction_winner_notifications(now), 0)

    @patch("app.auction_reminders.smtplib.SMTP")
    def test_scheduled_dispatch_sends_to_business_and_winner_once(self, smtp):
        self.app.config.update(
            REMINDER_TRIGGER_SECRET="test-secret",
            TELEGRAM_BOT_TOKEN=None,
        )
        self.create_auction(
            "Venta", closes_at=datetime.now(timezone.utc) - timedelta(minutes=1),
            bid="paid",
        )
        with patch("app.routes.send_due_auction_outbid_notifications", return_value=0), \
             patch("app.routes.send_due_auction_reminders", return_value=0), \
             patch("app.routes.send_due_auction_closing_reminders", return_value=0):
            client = self.app.test_client()
            headers = {"Authorization": "Bearer test-secret"}
            first = client.post("/api/internal/process-reminders", headers=headers)
            second = client.post("/api/internal/process-reminders", headers=headers)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json["sent"]["winner_notifications"], 1)
        self.assertEqual(second.json["sent"]["winner_notifications"], 0)
        recipients = [
            call.args[0]["To"]
            for call in smtp.return_value.__enter__.return_value.send_message.call_args_list
        ]
        self.assertCountEqual(recipients, ["remateonline@yahoo.com", "buyer@example.test"])


if __name__ == "__main__":
    unittest.main()
