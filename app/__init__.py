import os
from datetime import timedelta
from datetime import datetime

from flask import Flask, g, request, session
from flask_cors import CORS
from flask_migrate import Migrate

from config import Config
from .database import db
from .money import format_money

migrate = Migrate()


def create_app(config_class=Config):
    app = Flask(
        __name__,
        instance_relative_config=True,
        template_folder="../templates",
        static_folder="../static",
    )
    app.config.from_object(config_class)
    os.makedirs(app.instance_path, exist_ok=True)

    db.init_app(app)
    migrate.init_app(app, db)
    app.config.setdefault("SESSION_COOKIE_HTTPONLY", True)
    app.config.setdefault("SESSION_COOKIE_SAMESITE", "Lax")
    app.config.setdefault("PERMANENT_SESSION_LIFETIME", timedelta(hours=12))
    app.config.setdefault(
        "SESSION_COOKIE_SECURE",
        os.getenv("FLASK_ENV") == "production"
        or os.getenv("RENDER", "").lower() == "true",
    )
    origins = app.config.get("CORS_ORIGINS", "http://localhost:3000")
    CORS(app, resources={r"/api/*": {"origins": origins.split(",")}})

    # Import models so Flask-Migrate sees every table in the metadata.
    import models  # noqa: F401

    from .photo_storage import register_photo_commands
    from .routes import main_bp
    from routes.auction import auction_bp
    from routes.auth import auth_bp
    from routes.account import account_bp
    from routes.private_area import private_area_bp
    from routes.telegram_bot import telegram_bp

    app.register_blueprint(main_bp)
    app.register_blueprint(auction_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(account_bp)
    app.register_blueprint(private_area_bp)
    app.register_blueprint(telegram_bp)
    register_photo_commands(app)

    @app.before_request
    def load_current_user():
        from models.user import User

        user_id = session.get("user_id")
        g.current_user = db.session.get(User, user_id) if user_id else None
        if g.current_user is not None and not g.current_user.email_verified:
            session.pop("user_id", None)
            g.current_user = None

    @app.after_request
    def protect_verification_link(response):
        if request.endpoint == "auth.verify_email":
            response.headers["Cache-Control"] = "no-store"
            response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.context_processor
    def inject_template_helpers():
        from routes.security import generate_csrf_token

        return {
            "current_user": g.current_user,
            "csrf_token": generate_csrf_token,
            "current_year": datetime.now().year,
            "contact_email": app.config.get(
                "CONTACT_EMAIL", "remateonline@yahoo.com"
            ),
        }

    @app.template_filter("uyu")
    def format_uyu(value):
        return format_money(value)

    @app.template_filter("money")
    def format_currency(value, currency):
        return format_money(value, currency)

    @app.context_processor
    def inject_bid_helpers():
        from routes.auction import minimum_bid_increment

        return {"minimum_bid_increment": minimum_bid_increment}

    return app
