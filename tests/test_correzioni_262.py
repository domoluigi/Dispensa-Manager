"""Difetti corretti nella 2.6.2: date non valide, foto sostituita, tocchi rapidi, spreco.

python -m unittest discover -s tests   (dalla cartella del repository)
"""
import base64
import os
import struct
import sys
import tempfile
import threading
import unittest

os.environ.setdefault("DB_PATH", os.path.join(tempfile.mkdtemp(prefix="dispensa_test_"), "dispensa.db"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "dispensa_manager"))

import database  # noqa: E402

database.init_db()
from app import create_app  # noqa: E402

APP = create_app()
WWW = os.path.join(os.path.dirname(__file__), "..", "dispensa_manager", "www")


def foto(riempimento):
    return b"\xff\xd8\xff" + riempimento * 200


def data_url(contenuto):
    return "data:image/jpeg;base64," + base64.b64encode(contenuto).decode()


class Correzioni(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = APP.test_client()
        r = cls.c.post("/api/auth/login", json={"username": "admin", "password": "admin"})
        cls.h = {"Authorization": "Bearer " + r.get_json()["access_token"]}

    def nuovo(self, **extra):
        r = self.c.post("/api/prodotti", json={"nome": "Prova", "quantita": 2, **extra}, headers=self.h)
        self.assertEqual(r.status_code, 201, r.get_json())
        return r.get_json()["id"]

    def tutti(self):
        return {p["id"]: p for p in self.c.get("/api/prodotti", headers=self.h).get_json()}

    def put(self, pid, **dati):
        return self.c.put(f"/api/prodotti/{pid}", json=dati, headers=self.h)

    def varia(self, pid, **dati):
        return self.c.post(f"/api/prodotti/{pid}/variazione", json=dati, headers=self.h)

    # --- scadenza ---

    def test_data_non_valida_non_salva_niente(self):
        prima = len(self.tutti())
        for scadenza in ("31/12/2026", "2026-02-30", "domani", 20261231):
            r = self.c.post("/api/prodotti", json={"nome": "X", "scadenza": scadenza}, headers=self.h)
            self.assertEqual(r.status_code, 400, scadenza)
        self.assertEqual(len(self.tutti()), prima)

    def test_data_non_valida_in_modifica_lascia_tutto_com_era(self):
        pid = self.nuovo(scadenza="2027-05-10")
        self.assertEqual(self.put(pid, nome="Altro", scadenza="10/05/2027").status_code, 400)
        p = self.tutti()[pid]
        self.assertEqual((p["nome"], p["scadenza"]), ("Prova", "2027-05-10"))

    def test_scadenza_vuota_ammessa(self):
        pid = self.nuovo(scadenza="")
        self.assertIsNone(self.tutti()[pid]["scadenza"])
        self.assertEqual(self.put(pid, scadenza="2027-01-02").status_code, 200)
        self.assertEqual(self.put(pid, scadenza=None).status_code, 200)
        self.assertIsNone(self.tutti()[pid]["scadenza"])

    def test_una_data_malformata_gia_salvata_si_puo_correggere(self):
        pid = self.nuovo()
        conn = database.get_db()
        with conn:
            conn.execute("UPDATE prodotti SET scadenza='31/12/2026' WHERE id=?", (pid,))
        conn.close()
        self.assertEqual(self.put(pid, scadenza="2026-12-31").status_code, 200)

    # --- foto ---

    def test_foto_sostituita_cambia_indirizzo(self):
        pid = self.nuovo(immagine_url=data_url(foto(b"A")))
        a = self.tutti()[pid]["immagine_url"]
        self.assertEqual(self.put(pid, immagine_url=data_url(foto(b"B"))).status_code, 200)
        b = self.tutti()[pid]["immagine_url"]
        self.assertNotEqual(a, b)
        with self.c.get(b) as r:
            self.assertEqual(r.data, foto(b"B"))
        self.assertFalse(os.path.exists(os.path.join(database.IMAGES_DIR, os.path.basename(a))))

    def test_stessa_foto_non_si_cancella(self):
        pid = self.nuovo(immagine_url=data_url(foto(b"C")))
        self.assertEqual(self.put(pid, immagine_url=data_url(foto(b"C"))).status_code, 200)
        with self.c.get(self.tutti()[pid]["immagine_url"]) as r:
            self.assertEqual(r.status_code, 200)

    def test_foto_illeggibile_lascia_quella_di_prima(self):
        pid = self.nuovo(immagine_url=data_url(foto(b"D")))
        a = self.tutti()[pid]["immagine_url"]
        self.assertEqual(self.put(pid, immagine_url="data:image/jpeg;base64,").status_code, 400)
        self.assertEqual(self.tutti()[pid]["immagine_url"], a)
        with self.c.get(a) as r:
            self.assertEqual(r.status_code, 200)

    def test_foto_nuova_su_un_prodotto_ricomprato(self):
        ean = "8000000026201"
        pid = self.nuovo(ean=ean, immagine_url=data_url(foto(b"E")))
        a = self.tutti()[pid]["immagine_url"]
        self.c.post("/api/barcode-cache", json={"ean": ean, "nome": "Prova", "immagine_url": a}, headers=self.h)
        self.put(pid, quantita=0)
        self.assertEqual(self.nuovo(ean=ean, immagine_url=data_url(foto(b"F"))), pid)
        b = self.tutti()[pid]["immagine_url"]
        self.assertNotEqual(a, b)
        conn = database.get_db()
        try:
            in_cache = conn.execute("SELECT immagine_url FROM barcode_cache WHERE ean=?", (ean,)).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(in_cache, b)                # la cache dei codici non punta a un file cancellato

    def test_foto_con_nome_nuovo_nel_backup(self):
        pid = self.nuovo(immagine_url=data_url(foto(b"G")))
        nome = os.path.basename(self.tutti()[pid]["immagine_url"])
        backup = self.c.get("/api/admin/backup", headers=self.h).get_json()
        self.assertIn(nome, backup["immagini"])

    # --- quantita' ---

    def test_variazioni_contemporanee_contano_tutte(self):
        pid = self.nuovo(quantita=5)
        esiti = []

        def tocco():
            esiti.append(APP.test_client().post(f"/api/prodotti/{pid}/variazione", json={"delta": 1}, headers=self.h).status_code)
        fili = [threading.Thread(target=tocco) for _ in range(12)]
        [f.start() for f in fili]
        [f.join() for f in fili]
        self.assertEqual(esiti, [200] * 12)
        self.assertEqual(self.tutti()[pid]["quantita"], 17)

    def test_variazione_mai_sotto_zero_e_annulla_esatto(self):
        pid = self.nuovo(quantita=2)
        d = self.varia(pid, delta=-5).get_json()
        self.assertEqual((d["quantita"], d["variazione"]), (0, -2))
        d = self.varia(pid, delta=2, _skip_log=True).get_json()
        self.assertEqual(d["quantita"], 2)

    def test_variazione_non_valida(self):
        pid = self.nuovo()
        for delta in (0, None, "x", 5000):
            self.assertEqual(self.varia(pid, delta=delta).status_code, 400, delta)
        self.assertEqual(self.varia(999999, delta=1).status_code, 404)
        self.assertEqual(self.c.post(f"/api/prodotti/{pid}/variazione", json={"delta": 1}).status_code, 401)

    def test_variazione_registra_il_movimento_salvo_annulla(self):
        pid = self.nuovo(nome="Movimenti 262", quantita=3)
        self.varia(pid, delta=-1)
        self.varia(pid, delta=1, _skip_log=True)
        conn = database.get_db()
        try:
            righe = [tuple(r) for r in conn.execute("SELECT tipo, quantita FROM storico_movimenti WHERE nome='Movimenti 262' ORDER BY id")]
        finally:
            conn.close()
        self.assertEqual(righe, [("acquisto", 3), ("consumo", 1)])

    # --- spreco ---

    def test_eliminare_un_prodotto_finito_non_e_spreco(self):
        def stato():
            s = self.c.get("/api/statistiche", headers=self.h).get_json()
            return s["totali"]["eliminati"], s["spreco"]["eliminati_6m"], sum(m["eliminato"] for m in s["trend_6mesi"].values())
        finito, pieno = self.nuovo(), self.nuovo()
        self.put(finito, quantita=0)
        prima = stato()
        self.c.delete(f"/api/prodotti/{finito}", headers=self.h)
        self.assertEqual(stato(), prima)
        self.c.delete(f"/api/prodotti/{pieno}", headers=self.h)
        self.assertEqual(stato(), tuple(n + 1 for n in prima))

    # --- immagini del manifest ---

    def test_le_immagini_del_manifest_sono_png_con_le_misure_dichiarate(self):
        import json
        with open(os.path.join(WWW, "manifest.json"), encoding="utf-8") as f:
            m = json.load(f)
        for voce in m["icons"] + m["screenshots"]:
            with open(os.path.join(WWW, voce["src"].lstrip("/")), "rb") as f:
                d = f.read()
            self.assertEqual(d[:8], b"\x89PNG\r\n\x1a\n", voce["src"])
            self.assertEqual("%dx%d" % struct.unpack(">II", d[16:24]), voce["sizes"])
            self.assertIn(b"IEND", d[-12:])


if __name__ == "__main__":
    unittest.main()
