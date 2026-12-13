from pathlib import Path

from flask import Flask, request
from sqlalchemy import event
from werkzeug.exceptions import RequestEntityTooLarge

from Backend.config import Config
from Backend.errors import register_error_handlers
from Backend.extensions import csrf, db, login_manager, migrate

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIR = PROJECT_ROOT / "Frontend"
TEMPLATE_FOLDER = FRONTEND_DIR / "templates"
STATIC_FOLDER = FRONTEND_DIR / "static"
MIGRATIONS_FOLDER = PROJECT_ROOT / "migrations"


def _enable_sqlite_foreign_keys(connection, _record):
    cursor = connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys = ON")
        cursor.execute("PRAGMA foreign_keys")
        if cursor.fetchone() != (1,):
            raise RuntimeError("SQLite foreign key enforcement is required")
    finally:
        cursor.close()


def create_app(config_overrides=None):
    app = Flask(
        __name__,
        template_folder=str(TEMPLATE_FOLDER),
        static_folder=str(STATIC_FOLDER),
        static_url_path="/static",
        instance_path=str(PROJECT_ROOT / "instance"),
    )

    # Load application settings
    app.config.from_object(Config)
    if config_overrides is not None:
        app.config.update(config_overrides)

    @app.before_request
    def enforce_request_limits():
        # Register before CSRF: CSRF itself may parse request.form.
        if request.endpoint == "payments.submit":
            request.max_content_length = min(
                app.config["PAYMENT_REQUEST_MAX_BYTES"],
                app.config["MAX_CONTENT_LENGTH"],
            )
        limit = request.max_content_length
        if limit is not None and request.content_length is not None and request.content_length > limit:
            raise RequestEntityTooLarge()

    # Initialize extensions
    db.init_app(app)
    with app.app_context():
        for engine in db.engines.values():
            if engine.dialect.name == "sqlite":
                event.listen(engine, "connect", _enable_sqlite_foreign_keys)
    migrate.init_app(app, db, directory=str(MIGRATIONS_FOLDER))
    login_manager.init_app(app)
    csrf.init_app(app)

    # Import models so SQLAlchemy knows about them
    from Backend.database.models import (  # noqa: F401
        Appointment,
        Credential,
        MentorAvailability,
        MentorUnavailableDate,
        Message,
        Report,
        RoleApplication,
        User,
    )

    # Tell Flask-Login how to find a user by ID
    @login_manager.user_loader
    def load_user(user_id):
        try:
            user = db.session.get(User, int(user_id))
            # Flask-Login reloads this on each request. Returning None immediately
            # invalidates sessions for accounts deactivated since the last login.
            return user if user and user.is_active else None
        except (ValueError, TypeError):
            return None

    # Register application routes
    from Backend.routes.routes import main
    from Backend.finance.payments import payments
    from Backend.discord.discord_accounts import discord
    from Backend.auth.google_accounts import google
    from Backend.discord.discord_rooms import rooms
    from Backend.sessions.reschedules import reschedules

    app.register_blueprint(main)
    app.register_blueprint(payments)
    app.register_blueprint(discord)
    app.register_blueprint(google)
    app.register_blueprint(rooms)
    app.register_blueprint(reschedules)

    register_error_handlers(app)

    # Support reverse proxies (Vercel edge -> Render) by trusting the immediate
    # proxy hop's forwarded headers for client IP, protocol, host, and port.
    from werkzeug.middleware.proxy_fix import ProxyFix

    app.wsgi_app = ProxyFix(
        app.wsgi_app,
        x_for=1,
        x_proto=1,
        x_host=1,
        x_port=1,
        x_prefix=0,
    )

    return app
