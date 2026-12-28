import os
import re
import time
import logging
import threading
import json
from datetime import timedelta, datetime
from urllib.parse import urlparse
from flask import Flask, jsonify, make_response, send_from_directory, request
from flask_cors import CORS
from flask_jwt_extended import JWTManager
from database import APP_VERSION, get_ha_option, IMAGES_DIR, BACKUPS_DIR

WWW_DIR = os.path.join(os.path.dirname(__file__), "www")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)

OPTIONS_PATH = "/data/options.json"

# Dalla 2.1.0 le librerie (Chart.js, ZXing, Tesseract) sono in www/vendor: nessuna CDN.
# 'unsafe-inline' serve agli handler onclick; 'wasm-unsafe-eval' e i worker blob: a Tesseract.
CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self' 'unsafe-inline' 'unsafe-eval' 'wasm-unsafe-eval' blob:",
    "worker-src 'self' blob:",
    "connect-src 'self' blob: data:",
    "img-src 'self' data: blob: https:",
    "style-src 'self' 'unsafe-inline'",
    "media-src 'self' blob: mediastream:",
    "font-src 'self' data:",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'self'",
])
_JWT_SECRET_CACHE = None

# Backup automatico ogni 7 giorni (controllato ogni ora, sovrascrive auto_backup.json)
AUTO_BACKUP_INTERVAL_DAYS = 7
AUTO_BACKUP_CHECK_INTERVAL_SECONDS = 3600  # 1h


def _load_jwt_secret() -> str:
    global _JWT_SECRET_CACHE
    if _JWT_SECRET_CACHE:
        return _JWT_SECRET_CACHE
    secret = os.environ.get("JWT_SECRET_KEY", "")
    if not secret:
        try:
            with open(OPTIONS_PATH) as f:
                opts = json.load(f)
            secret = opts.get("jwt_secret_key", "")
        except Exception:
            pass
    if not secret:
        secret = _get_or_create_secret_in_db()
    _JWT_SECRET_CACHE = secret
    return secret


def _get_or_create_secret_in_db() -> str:
    import sqlite3, os as _os
    db_path = _os.environ.get("DB_PATH", "/config/dispensa.db")
    try:
        conn = sqlite3.connect(db_path)
        conn.execute("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, description TEXT, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP)")
        row = conn.execute("SELECT value FROM app_settings WHERE key='jwt_secret_key'").fetchone()
        if row:
            conn.close()
            return row[0]
        secret = _os.urandom(32).hex()
        conn.execute("INSERT INTO app_settings (key, value, description) VALUES (?, ?, ?)",
                     ("jwt_secret_key", secret, "Chiave segreta JWT — generata automaticamente"))
        conn.commit()
        conn.close()
        return secret
    except Exception:
        return _os.urandom(32).hex()


def _sync_ha_on_startup():
    """Aggiorna i sensori HA all'avvio dell'addon (dopo 5s per dare tempo a Flask)."""
    time.sleep(5)
    try:
        from routes.products import aggiorna_sensori_ha
        aggiorna_sensori_ha()
        logger.info("Sync sensori HA all'avvio completato")
    except Exception as e:
        logger.warning("Sync sensori HA all'avvio fallito: %s", e)


def _auto_backup_loop():
    """Thread daemon: ogni ora verifica se il backup automatico è invecchiato (>7gg)
    e in tal caso lo rigenera sovrascrivendo auto_backup.json."""
    time.sleep(60)  # Attendi avvio completo
    auto_path = os.path.join(BACKUPS_DIR, "auto_backup.json")
    while True:
        try:
            os.makedirs(BACKUPS_DIR, exist_ok=True)
            should_backup = True
            if os.path.exists(auto_path):
                age_seconds = time.time() - os.path.getmtime(auto_path)
                should_backup = age_seconds > (AUTO_BACKUP_INTERVAL_DAYS * 24 * 3600)
            if should_backup:
                from routes.admin import scrivi_backup_auto
                scrivi_backup_auto()
                size_kb = os.path.getsize(auto_path) / 1024
                logger.info("Backup automatico settimanale completato: %s (%.1f KB)", auto_path, size_kb)
        except Exception as e:
            logger.error("Errore loop backup automatico: %s", e)
        time.sleep(AUTO_BACKUP_CHECK_INTERVAL_SECONDS)


CERT_CHECK_SECONDS = 3600


def _firma_certificato(cert, key):
    return tuple((st.st_mtime_ns, st.st_size) for st in (os.stat(cert), os.stat(key)))


def _ricarica_certificato(server, cert, key, firma):
    """Se i file sono cambiati (rinnovo) le connessioni nuove usano il certificato nuovo; quelle aperte continuano.
    Ritorna la firma in uso: se i file non sono leggibili o non combaciano resta la vecchia e si riprova."""
    from cheroot.ssl.builtin import BuiltinSSLAdapter
    try:
        nuova = _firma_certificato(cert, key)
        if nuova == firma:
            return firma
        server.ssl_adapter = BuiltinSSLAdapter(cert, key)      # solleva se certificato e chiave non combaciano
    except Exception as e:
        logger.warning("Certificato HTTPS non ricaricato, resta quello in uso: %s", e)
        return firma
    logger.info("Certificato HTTPS rinnovato e ricaricato (%s)", os.path.basename(cert))
    return nuova


def _sorveglia_certificato(server, cert, key, firma):
    while True:
        time.sleep(CERT_CHECK_SECONDS)
        firma = _ricarica_certificato(server, cert, key, firma)


def _start_https(app):
    """v2.0.20: HTTPS in LAN sulla porta 5443 con il certificato di /ssl.
    Serve alla fotocamera: il browser concede getUserMedia solo in un
    contesto sicuro. La porta 5000 resta HTTP per Ingress."""
    if get_ha_option("ssl", "false").lower() not in ("true", "1"):
        return
    cert = os.path.join("/ssl", get_ha_option("certfile", "fullchain.pem"))
    key = os.path.join("/ssl", get_ha_option("keyfile", "privkey.pem"))
    if not (os.path.isfile(cert) and os.path.isfile(key)):
        logger.error("HTTPS non avviato: mancano %s o %s", cert, key)
        return
    from cheroot import wsgi
    from cheroot.ssl.builtin import BuiltinSSLAdapter
    server = wsgi.Server(("0.0.0.0", 5443), app, numthreads=8, server_name="Dispensa")
    firma = _firma_certificato(cert, key)       # prima di leggerli: un rinnovo in questo istante si vede al giro dopo
    server.ssl_adapter = BuiltinSSLAdapter(cert, key)
    threading.Thread(target=server.start, daemon=True).start()
    threading.Thread(target=_sorveglia_certificato, args=(server, cert, key, firma), daemon=True).start()
    logger.info("HTTPS attivo sulla porta 5443 (%s)", os.path.basename(cert))


def create_app():
    app = Flask(__name__)

    jwt_secret = _load_jwt_secret()
    app.config["JWT_SECRET_KEY"] = jwt_secret
    app.config["JWT_ACCESS_TOKEN_EXPIRES"] = timedelta(hours=1)
    app.config["JWT_REFRESH_TOKEN_EXPIRES"] = timedelta(days=30)
    app.config["HA_URL"] = os.environ.get("HA_URL", "http://supervisor/core")
    app.config["HA_TOKEN"] = os.environ.get("SUPERVISOR_TOKEN", "")
    # Limite upload (per restore backup): 64 MB
    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024 * 1024

    # CORS (v2.0.19): il frontend chiama l'API sulla STESSA origine (tunnel o
    # Ingress), quindi di norma non serve. Si abilita solo per l'origine
    # indicata in cloudflare_url (frontend servito da un dominio diverso).
    cf_origin = get_ha_option("cloudflare_url", "").rstrip("/")
    if cf_origin:
        CORS(app, resources={r"/api/*": {
            "origins": [cf_origin],
            "allow_headers": ["Content-Type", "Authorization", "x-api-key"],
            "methods": ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        }})

    @app.after_request
    def security_headers(resp):
        """Header di sicurezza (v2.0.19). La CSP ammette script inline (handler
        onclick e script anti-FOUC) ma limita da dove si caricano script e
        dove si inviano dati: un eventuale XSS non puo' esfiltrare verso
        domini terzi via fetch/XHR."""
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        resp.headers.setdefault("Permissions-Policy", "camera=(self), microphone=(), geolocation=()")
        resp.headers.setdefault("Content-Security-Policy", CSP)
        return resp

    JWTManager(app)

    from flask_jwt_extended import exceptions as jwt_exc

    @app.errorhandler(jwt_exc.NoAuthorizationError)
    @app.errorhandler(jwt_exc.InvalidHeaderError)
    def handle_jwt_error(e):
        return jsonify({"error": "Token mancante o non valido"}), 401

    from routes.auth_routes import bp as auth_bp
    from routes.products import bp as products_bp
    from routes.shopping import bp as shopping_bp
    from routes.admin import bp as admin_bp
    from routes.riclassifica import bp as riclassifica_bp
    from routes.inventario import bp as inventario_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(products_bp)
    app.register_blueprint(shopping_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(riclassifica_bp)
    app.register_blueprint(inventario_bp)

    @app.route("/")
    def index():
        cf_url = get_ha_option("cloudflare_url", "").rstrip("/")
        # v2.0.20: l'URL esterno si inietta solo se la pagina e' servita da
        # quel dominio. Da LAN (HTTPS 5443) o Ingress l'API resta sulla stessa
        # origine: altrimenti il frontend chiamerebbe il tunnel e il login
        # (Cloudflare Access) fallirebbe.
        if cf_url and urlparse(cf_url).netloc.lower() != request.host.lower():
            cf_url = ""
        try:
            with open(os.path.join(WWW_DIR, "index.html"), "r", encoding="utf-8-sig") as fh:
                html = fh.read()
            html = html.replace('<meta name="cf-url" content="">', f'<meta name="cf-url" content="{cf_url}">')
            html = re.sub(r'<meta name="app-version" content="[^"]*">', f'<meta name="app-version" content="{APP_VERSION}">', html)
            html = re.sub(r"Dispensa Manager v\d+\.\d+\.\d+", f"Dispensa Manager v{APP_VERSION}", html)
            html = html.replace('?v=__VER__', f'?v={APP_VERSION}')
            resp = make_response(html)
            resp.headers["Content-Type"] = "text/html; charset=utf-8"
            resp.headers["Cache-Control"] = "no-cache"
            return resp
        except Exception as e:
            logger.error("Errore index: %s", e)
            return send_from_directory(WWW_DIR, "index.html")

    @app.route("/sw.js")
    def service_worker():
        resp = send_from_directory(WWW_DIR, "sw.js")
        resp.headers["Service-Worker-Allowed"] = "/"
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    # ── Serve immagini prodotti salvate su filesystem ────────────────────────
    @app.route("/dispensa-images/<filename>")
    def serve_dispensa_image(filename):
        """Serve immagini prodotti da /config/dispensa/images/.
        Cache lunga (1 anno, immutable) perché il nome contiene l'impronta
        del contenuto: una foto sostituita ha un indirizzo nuovo (save_image_to_fs)."""
        # Path traversal protection: filename deve essere semplice
        if "/" in filename or "\\" in filename or filename.startswith("."):
            return "", 400
        try:
            resp = send_from_directory(IMAGES_DIR, filename)
            resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            return resp
        except Exception:
            return "", 404

    @app.route("/<path:filename>")
    def static_files(filename):
        resp = send_from_directory(WWW_DIR, filename)
        resp.headers["Cache-Control"] = "public, max-age=86400"
        return resp

    @app.route("/api/health")
    def health():
        return jsonify({"status": "ok", "version": APP_VERSION, "timestamp": datetime.now().isoformat()})

    return app


if __name__ == "__main__":
    from database import init_db
    init_db()
    logger.info("Dispensa Manager v%s avviato su porta 5000", APP_VERSION)
    # Sync sensori HA in background (best-effort, non blocca lo startup)
    threading.Thread(target=_sync_ha_on_startup, daemon=True).start()
    # Backup automatico ogni 7 giorni
    threading.Thread(target=_auto_backup_loop, daemon=True).start()
    # Sincronizzazione della lista della spesa con la lista to-do di Home Assistant (widget del telefono)
    import sync_todo
    sync_todo.avvia_thread()
    app = create_app()
    # v2.0.20: HTTPS opzionale in parallelo (porta 5443); un errore qui non
    # deve impedire l'avvio della porta 5000
    try:
        _start_https(app)
    except Exception as e:
        logger.error("HTTPS non avviato: %s", e)
    # v2.0.19: server WSGI di produzione (Waitress) al posto del server di
    # sviluppo di Flask, che non va esposto su Internet.
    from waitress import serve
    serve(app, host="0.0.0.0", port=5000, threads=8, ident="Dispensa")
