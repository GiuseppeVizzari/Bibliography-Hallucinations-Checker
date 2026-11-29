import logging
import os
import secrets
from flask import Flask, render_template
from flask_wtf.csrf import CSRFProtect

csrf = CSRFProtect()

def create_app():
    app = Flask(__name__)
    app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 16MB max upload
    app.config['WTF_CSRF_ENABLED'] = True

    # Configure logging: level controlled by LOG_LEVEL env var (default: INFO)
    log_level = os.environ.get('LOG_LEVEL', 'INFO').upper()
    logging.basicConfig(
        level=getattr(logging, log_level, logging.INFO),
        format='%(asctime)s [%(levelname)s] %(name)s: %(message)s',
        stream=None,  # defaults to stderr
    )

    # An unset SECRET_KEY falls back to a random per-process key. That keeps a
    # single-worker dev server working, but signed cookies/sessions won't
    # survive restarts or be shared across workers — set a stable value in prod.
    secret_key = os.environ.get('SECRET_KEY')
    if secret_key is None:
        secret_key = secrets.token_hex(16)
        logging.getLogger(__name__).warning(
            "SECRET_KEY not set — using an ephemeral per-process key. "
            "Set a stable SECRET_KEY env var for production or multi-worker "
            "deployments so signed cookies and sessions persist."
        )
    app.config['SECRET_KEY'] = secret_key

    from .routes import bp as main_bp
    app.register_blueprint(main_bp)

    csrf.init_app(app)

    # Error handler for file size limit
    @app.errorhandler(413)
    def request_entity_too_large(error):
        return render_template('error_413.html', max_size_mb=16), 413

    return app
