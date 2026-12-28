import sqlite3
import json
import os
import logging
import secrets
import base64
import hashlib
import uuid
import bcrypt

from normalizza import token_chiave
from reparti import reparto_di

logger = logging.getLogger(__name__)

DB_PATH = os.environ.get("DB_PATH", "/config/dispensa.db")
OPTIONS_PATH = "/data/options.json"

# Cartella per immagini salvate su filesystem (non più nel DB)
IMAGES_DIR = os.path.join(os.path.dirname(DB_PATH), "dispensa", "images")
BACKUPS_DIR = os.path.join(os.path.dirname(DB_PATH), "dispensa", "backups")

APP_VERSION = "2.6.3"
SCHEMA_VERSION = 11


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    # DELETE e non WAL: in WAL il file dispensa.db-wal compare e sparisce a ogni connessione e il backup di Home Assistant,
    # che archivia /config file per file, falliva quando lo trovava gia' sparito (2.6.1). Con DELETE il file
    # temporaneo (-journal) esiste solo per i millisecondi di una scrittura. Un DB ancora in WAL viene convertito qui.
    conn.execute("PRAGMA journal_mode=DELETE")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def get_ha_option(key: str, default: str = "") -> str:
    try:
        with open(OPTIONS_PATH) as f:
            opts = json.load(f)
        value = opts.get(key, default)
        if value is None:
            return default
        return str(value) if not isinstance(value, str) else value
    except Exception:
        return default


def get_api_key() -> str:
    """Restituisce la API key persistente per automazioni HA."""
    conn = get_db()
    try:
        row = conn.execute("SELECT value FROM app_settings WHERE key='api_key'").fetchone()
        if row and row["value"]:
            return row["value"]
        key = "dk_" + secrets.token_urlsafe(32)
        with conn:
            conn.execute(
                "INSERT OR IGNORE INTO app_settings (key, value, description) VALUES (?, ?, ?)",
                ("api_key", key, "API key per automazioni HA (rest_command)"),
            )
        row = conn.execute("SELECT value FROM app_settings WHERE key='api_key'").fetchone()
        return row["value"] if row else key
    finally:
        conn.close()


def regenerate_api_key() -> str:
    key = "dk_" + secrets.token_urlsafe(32)
    conn = get_db()
    try:
        with conn:
            set_setting(conn, "api_key", key)
    finally:
        conn.close()
    logger.info("API key rigenerata da admin")
    return key


def save_image_to_fs(data_url: str, prodotto_id: int) -> str:
    """Decodifica una data-URL base64 e salva l'immagine su filesystem.
    Ritorna il path relativo /dispensa-images/<id>-<impronta>.<ext> da salvare nel DB: il nome cambia con il
    contenuto, perche' i browser tengono ogni immagine in cache per un anno senza richiederla.
    Se non è una data-URL, ritorna il valore originale immutato."""
    if not data_url or not data_url.startswith("data:image/"):
        return data_url
    try:
        os.makedirs(IMAGES_DIR, exist_ok=True)
        header, b64data = data_url.split(",", 1)
        ext = "jpg"
        if "png" in header.lower():
            ext = "png"
        elif "webp" in header.lower():
            ext = "webp"
        dati = base64.b64decode(b64data)
        if not dati:
            raise ValueError("immagine vuota")
        nome = f"{prodotto_id}-{hashlib.sha256(dati).hexdigest()[:8]}.{ext}"
        with open(os.path.join(IMAGES_DIR, nome), "wb") as f:
            f.write(dati)
        rel = f"/dispensa-images/{nome}"
        logger.info("Immagine prodotto %d salvata su FS (%d bytes)", prodotto_id, len(b64data))
        return rel
    except Exception as e:
        logger.error("Errore salvataggio immagine prodotto %d: %s", prodotto_id, e)
        return ""  # fallback: rimuove immagine corrotta


def aggiorna_riferimenti_immagine(conn, vecchia: str, nuova: str):
    """La foto di un prodotto e' stata sostituita: chi usava lo stesso file (altre righe, cache dei codici) segue la nuova."""
    for tabella in ("prodotti", "barcode_cache"):
        conn.execute(f"UPDATE {tabella} SET immagine_url=? WHERE immagine_url=?", (nuova, vecchia))


def delete_image_from_fs(image_path: str):
    """Elimina file immagine da FS se path inizia con /dispensa-images/."""
    if not image_path or not image_path.startswith("/dispensa-images/"):
        return
    try:
        filename = image_path.replace("/dispensa-images/", "")
        filepath = os.path.join(IMAGES_DIR, filename)
        if os.path.exists(filepath):
            os.remove(filepath)
    except Exception as e:
        logger.warning("Impossibile rimuovere immagine %s: %s", image_path, e)


def _migra_immagini_su_fs(conn):
    """Migrazione one-shot: sposta tutte le immagini base64 dal DB al filesystem."""
    rows = conn.execute(
        "SELECT id, immagine_url FROM prodotti WHERE immagine_url LIKE 'data:image/%'"
    ).fetchall()
    if not rows:
        return 0
    count = 0
    for r in rows:
        new_path = save_image_to_fs(r["immagine_url"], r["id"])
        if new_path != r["immagine_url"]:
            conn.execute("UPDATE prodotti SET immagine_url=? WHERE id=?", (new_path, r["id"]))
            count += 1
    return count


def _get_schema_version(conn):
    try:
        row = conn.execute("SELECT value FROM app_settings WHERE key='schema_version'").fetchone()
        return int(row["value"]) if row else 0
    except sqlite3.OperationalError:
        return 0


def _set_schema_version(conn, version):
    conn.execute(
        "INSERT OR REPLACE INTO app_settings (key, value, description) VALUES (?, ?, ?)",
        ("schema_version", str(version), "Versione schema DB interna"),
    )


def _migra_lista_v8(conn):
    """Lista della spesa 2.2.0: colonne per reparti/sincronizzazione, tabelle di servizio e pulizia delle voci
    che le versioni precedenti aggiungevano da sole per ogni prodotto esaurito.

    Quelle voci automatiche non si perdono: i prodotti esauriti restano in dispensa e diventano suggerimenti.
    Per sicurezza le righe tolte si copiano in lista_spesa_legacy."""
    for colonna, tipo in [("uid", "TEXT"), ("origine", "TEXT DEFAULT 'manuale'"), ("nome_norm", "TEXT"),
                          ("reparto", "TEXT"), ("aggiunto_da", "TEXT"), ("aggiornato_il", "TEXT"),
                          ("completato_il", "TEXT")]:
        try:
            conn.execute(f"ALTER TABLE lista_spesa ADD COLUMN {colonna} {tipo}")
        except sqlite3.OperationalError:
            pass   # gia' presente
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS suggerimenti_ignorati (
            prodotto_id INTEGER PRIMARY KEY,
            data TEXT
        );
        CREATE TABLE IF NOT EXISTS spesa_storico (
            nome_norm TEXT PRIMARY KEY,
            nome TEXT NOT NULL,
            volte INTEGER DEFAULT 1,
            ultimo TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_lista_nome_norm ON lista_spesa(nome_norm);
        CREATE TABLE IF NOT EXISTS lista_spesa_legacy AS SELECT * FROM lista_spesa WHERE 0;
    """)
    esauriti = conn.execute("SELECT ean, nome FROM prodotti WHERE quantita<=0").fetchall()
    eans = {e["ean"] for e in esauriti if e["ean"]}
    nomi = {(e["nome"] or "").lower() for e in esauriti}
    righe = conn.execute("SELECT * FROM lista_spesa ORDER BY id").fetchall()
    adesso = conn.execute("SELECT datetime('now')").fetchone()[0]
    auto = []
    with conn:
        for r in righe:
            if not r["completato"] and ((r["ean"] and r["ean"] in eans) or (r["nome"] or "").lower() in nomi):
                auto.append(r["id"])
                continue
            conn.execute(
                "UPDATE lista_spesa SET uid=COALESCE(NULLIF(uid,''), ?), origine=COALESCE(origine, 'manuale'), "
                "nome_norm=?, reparto=?, aggiornato_il=COALESCE(aggiornato_il, ?) WHERE id=?",
                (uuid.uuid4().hex, " ".join(sorted(token_chiave(r["nome"]))), reparto_di(r["nome"], r["marca"]), adesso, r["id"]),
            )
        if auto:
            segnaposto = ",".join("?" * len(auto))
            conn.execute(f"INSERT INTO lista_spesa_legacy SELECT * FROM lista_spesa WHERE id IN ({segnaposto})", auto)
            conn.execute(f"DELETE FROM lista_spesa WHERE id IN ({segnaposto})", auto)
    logger.info("Lista spesa v8: %d voci manuali conservate, %d voci automatiche tolte (ora sono suggerimenti)",
                len(righe) - len(auto), len(auto))


def init_db():
    conn = get_db()

    conn.executescript("""
        CREATE TABLE IF NOT EXISTS prodotti (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ean TEXT,
            nome TEXT NOT NULL,
            marca TEXT,
            categoria TEXT,
            immagine_url TEXT,
            quantita INTEGER DEFAULT 1,
            scadenza TEXT,
            data_inserimento TEXT DEFAULT (datetime('now')),
            note TEXT,
            nutriments TEXT,
            nutriscore TEXT,
            posizione TEXT DEFAULT 'Dispensa',
            prezzo REAL
        );

        CREATE TABLE IF NOT EXISTS barcode_cache (
            ean TEXT PRIMARY KEY,
            nome TEXT NOT NULL,
            marca TEXT,
            categoria TEXT,
            immagine_url TEXT,
            nutriscore TEXT,
            nutriments TEXT,
            data_inserimento TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS lista_spesa (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nome TEXT NOT NULL,
            quantita INTEGER DEFAULT 1,
            ean TEXT,
            marca TEXT,
            completato INTEGER DEFAULT 0,
            data_aggiunta TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS storico_movimenti (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ean TEXT,
            nome TEXT NOT NULL,
            marca TEXT,
            categoria TEXT,
            tipo TEXT NOT NULL,
            quantita INTEGER DEFAULT 1,
            prezzo REAL,
            data TEXT DEFAULT (datetime('now'))
        );

        CREATE INDEX IF NOT EXISTS idx_prodotti_scadenza ON prodotti(scadenza);
        CREATE INDEX IF NOT EXISTS idx_prodotti_ean ON prodotti(ean);
        CREATE INDEX IF NOT EXISTS idx_prodotti_categoria ON prodotti(categoria);
        CREATE INDEX IF NOT EXISTS idx_movimenti_data ON storico_movimenti(data);
        CREATE INDEX IF NOT EXISTS idx_movimenti_tipo_data ON storico_movimenti(tipo, data);
    """)

    for alter in [
        "ALTER TABLE prodotti ADD COLUMN nutriments TEXT",
        "ALTER TABLE prodotti ADD COLUMN nutriscore TEXT",
        "ALTER TABLE prodotti ADD COLUMN posizione TEXT DEFAULT 'Dispensa'",
        "ALTER TABLE prodotti ADD COLUMN prezzo REAL",
        "ALTER TABLE barcode_cache ADD COLUMN nutriscore TEXT",
        "ALTER TABLE barcode_cache ADD COLUMN nutriments TEXT",
        "ALTER TABLE storico_movimenti ADD COLUMN prezzo REAL",
    ]:
        try:
            conn.execute(alter)
        except Exception:
            pass

    conn.executescript("""
        CREATE TABLE IF NOT EXISTS app_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            description TEXT,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            is_admin INTEGER NOT NULL DEFAULT 0,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            last_login DATETIME
        );
    """)

    conn.executescript("""
        CREATE TABLE IF NOT EXISTS login_attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ip TEXT NOT NULL,
            username TEXT,
            success INTEGER NOT NULL DEFAULT 0,
            attempted_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );

        CREATE INDEX IF NOT EXISTS idx_login_attempts_ip ON login_attempts(ip, attempted_at);

        CREATE TABLE IF NOT EXISTS ip_bans (
            ip TEXT PRIMARY KEY,
            banned_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            reason TEXT DEFAULT 'Tentativi di accesso eccessivi'
        );
    """)

    current = _get_schema_version(conn)

    if current < 2:
        logger.info("Migrazione schema DB: v%d → v2", current)
        with conn:
            _seed_defaults(conn)
            _set_schema_version(conn, 2)
        current = 2

    if current < 3:
        logger.info("Migrazione schema DB: v2 → v3 (IP ban tables)")
        with conn:
            _set_schema_version(conn, 3)
        current = 3

    if current < 4:
        logger.info("Migrazione schema DB: v3 → v4 (IP ban configurabili)")
        with conn:
            conn.execute(
                "INSERT OR IGNORE INTO app_settings (key, value, description) VALUES (?, ?, ?)",
                ("max_login_attempts", "3", "Tentativi di login falliti max prima del ban IP"),
            )
            conn.execute(
                "INSERT OR IGNORE INTO app_settings (key, value, description) VALUES (?, ?, ?)",
                ("ban_window_minutes", "15", "Finestra temporale (minuti) per contare i tentativi falliti"),
            )
            _set_schema_version(conn, 4)
        current = 4

    if current < 5:
        logger.info("Migrazione schema DB: v4 → v5 (notifiche Telegram granulari)")
        with conn:
            conn.execute(
                "INSERT OR IGNORE INTO app_settings (key, value, description) VALUES (?, ?, ?)",
                ("notif_telegram_acquisto", "1", "Notifica Telegram quando aggiungi un prodotto"),
            )
            conn.execute(
                "INSERT OR IGNORE INTO app_settings (key, value, description) VALUES (?, ?, ?)",
                ("notif_telegram_modifica", "1", "Notifica Telegram quando modifichi un prodotto"),
            )
            conn.execute(
                "INSERT OR IGNORE INTO app_settings (key, value, description) VALUES (?, ?, ?)",
                ("notif_telegram_eliminazione", "1", "Notifica Telegram quando elimini un prodotto"),
            )
            _set_schema_version(conn, 5)
        current = 5

    if current < 6:
        logger.info("Migrazione schema DB: v5 → v6 (immagini su FS, prezzo opzionale, indici)")
        # Migra immagini base64 → filesystem
        try:
            n = _migra_immagini_su_fs(conn)
            conn.commit()
            if n > 0:
                logger.info("Migrate %d immagini base64 → filesystem", n)
        except Exception as e:
            logger.error("Errore migrazione immagini: %s", e)
        with conn:
            _set_schema_version(conn, 6)
        current = 6

    if current < 7:
        logger.info("Migrazione schema DB: v6 → v7 (ban IP con scadenza)")
        try:
            conn.execute("ALTER TABLE ip_bans ADD COLUMN scade_il DATETIME")   # NULL = permanente (i ban esistenti restano tali)
        except sqlite3.OperationalError:
            pass   # colonna gia' presente
        with conn:
            conn.execute(
                "INSERT OR IGNORE INTO app_settings (key, value, description) VALUES (?, ?, ?)",
                ("ban_durata_minuti", "60", "Durata del ban IP automatico in minuti (0 = permanente)"),
            )
            _set_schema_version(conn, 7)
        current = 7

    if current < 8:
        logger.info("Migrazione schema DB: v7 → v8 (lista della spesa con suggeriti)")
        _migra_lista_v8(conn)
        with conn:
            _set_schema_version(conn, 8)
        current = 8

    if current < 9:
        logger.info("Migrazione schema DB: v8 → v9 (sincronizzazione con le liste to-do di Home Assistant)")
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS spesa_sync_map (
                connettore TEXT NOT NULL,
                uid_remoto TEXT NOT NULL,
                voce_id INTEGER NOT NULL,
                summary_visto TEXT,
                status_visto TEXT,
                mancante INTEGER DEFAULT 0,
                PRIMARY KEY (connettore, uid_remoto)
            );
            CREATE INDEX IF NOT EXISTS idx_sync_voce ON spesa_sync_map(connettore, voce_id);
        """)
        with conn:
            conn.execute(
                "INSERT OR IGNORE INTO app_settings (key, value, description) VALUES (?, ?, ?)",
                ("todo_widget_entity", "todo.lista_della_spesa",
                 "Lista to-do di Home Assistant per i widget del telefono (vuoto = disattivata)"),
            )
            conn.execute(
                "INSERT OR IGNORE INTO app_settings (key, value, description) VALUES (?, ?, ?)",
                ("todo_sync_attivo", "1", "Sincronizzazione della lista della spesa con Home Assistant (1 = attiva, 0 = ferma)"),
            )
            _set_schema_version(conn, 9)
        current = 9

    if current < 10:
        logger.info("Migrazione schema DB: v9 → v10 (posizioni: saponi e altro, riclassifica)")
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS posizioni_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                lotto TEXT NOT NULL,
                prodotto_id INTEGER NOT NULL,
                da TEXT,
                a TEXT,
                data TEXT DEFAULT (datetime('now'))
            );
            CREATE INDEX IF NOT EXISTS idx_pos_log_lotto ON posizioni_log(lotto);
            CREATE TABLE IF NOT EXISTS riclassifica_ignorati (
                prodotto_id INTEGER PRIMARY KEY,
                posizione TEXT,
                data TEXT DEFAULT (datetime('now'))
            );
        """)
        with conn:
            _set_schema_version(conn, 10)
        current = 10

    if current < 11:
        logger.info("Migrazione schema DB: v10 → v11 (dieta, ingredienti, nuovo inventario)")
        for alter in [
            "ALTER TABLE prodotti ADD COLUMN ingredienti TEXT",
            "ALTER TABLE prodotti ADD COLUMN off_dati TEXT",
            "ALTER TABLE prodotti ADD COLUMN nova INTEGER",
            "ALTER TABLE prodotti ADD COLUMN dieta_override TEXT",
            "ALTER TABLE barcode_cache ADD COLUMN ingredienti TEXT",
            "ALTER TABLE barcode_cache ADD COLUMN off_dati TEXT",
            "ALTER TABLE barcode_cache ADD COLUMN nova INTEGER",
        ]:
            try:
                conn.execute(alter)
            except sqlite3.OperationalError:
                pass   # colonna gia' presente
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS azzeramento_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                lotto TEXT NOT NULL,
                prodotto_id INTEGER NOT NULL,
                quantita_prima INTEGER NOT NULL,
                data TEXT DEFAULT (datetime('now'))
            );
            CREATE INDEX IF NOT EXISTS idx_azzeramento_lotto ON azzeramento_log(lotto);
        """)
        with conn:
            for chiave, valore, desc in (
                ("riscansione_attiva", "0", "Modalita' riscansione: sospende suggeriti, report degli esauriti e notifiche di acquisto"),
                ("riscansione_lotto", "", "Ultimo azzeramento dell'inventario (per l'Annulla e il conteggio)"),
                ("dieta_profilo", "vegana", "Dieta di casa: vegana, vegetariana o nessuna (evidenzia cio' che non va bene)"),
            ):
                conn.execute("INSERT OR IGNORE INTO app_settings (key, value, description) VALUES (?, ?, ?)", (chiave, valore, desc))
            _set_schema_version(conn, 11)
        current = 11

    conn.close()

    # API key auto-generata al primo avvio (idempotente)
    get_api_key()

    # Crea cartelle se mancanti
    try:
        os.makedirs(IMAGES_DIR, exist_ok=True)
        os.makedirs(BACKUPS_DIR, exist_ok=True)
    except Exception as e:
        logger.warning("Impossibile creare cartelle dispensa: %s", e)


def _seed_defaults(conn):
    ha_opts = {}
    try:
        with open(OPTIONS_PATH) as f:
            ha_opts = json.load(f)
    except Exception:
        pass

    defaults = [
        ("giorni_alert_scadenza", str(ha_opts.get("giorni_alert_scadenza", 3)),
         "Giorni prima della scadenza per inviare alert"),
        ("soglia_scorte_minime", str(ha_opts.get("soglia_scorte_minime", 1)),
         "Quantità minima prima di avvisare scorta esaurita"),
        ("max_login_attempts", "3",
         "Tentativi di login falliti max prima del ban IP"),
        ("ban_window_minutes", "15",
         "Finestra temporale (minuti) per contare i tentativi falliti"),
        ("notif_telegram_acquisto", "1",
         "Notifica Telegram quando aggiungi un prodotto"),
        ("notif_telegram_modifica", "1",
         "Notifica Telegram quando modifichi un prodotto"),
        ("notif_telegram_eliminazione", "1",
         "Notifica Telegram quando elimini un prodotto"),
    ]
    for key, value, desc in defaults:
        conn.execute(
            "INSERT OR IGNORE INTO app_settings (key, value, description) VALUES (?, ?, ?)",
            (key, value, desc),
        )

    row = conn.execute("SELECT COUNT(*) as cnt FROM users").fetchone()
    if row["cnt"] == 0:
        pw_hash = bcrypt.hashpw(b"admin", bcrypt.gensalt()).decode()
        conn.execute(
            "INSERT INTO users (username, password_hash, is_admin) VALUES (?, ?, 1)",
            ("admin", pw_hash),
        )
        logger.warning("SICUREZZA: utente admin creato con password 'admin' — cambiala subito!")


def get_settings(conn) -> dict:
    rows = conn.execute(
        "SELECT key, value FROM app_settings WHERE key != 'schema_version'"
    ).fetchall()
    return {r["key"]: r["value"] for r in rows}


def get_setting(conn, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM app_settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def riscansione_attiva(conn) -> bool:
    """True durante una riscansione dell'inventario: niente suggeriti, report degli esauriti e notifiche di acquisto."""
    return get_setting(conn, "riscansione_attiva", "0") == "1"


def set_setting(conn, key: str, value: str):
    conn.execute(
        "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP",
        (key, value),
    )
