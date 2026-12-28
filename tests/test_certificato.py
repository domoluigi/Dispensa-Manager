"""Il certificato HTTPS rinnovato si usa senza riavviare: server vero su una porta libera.

python -m unittest discover -s tests   (dalla cartella del repository; serve il comando openssl)
"""
import hashlib
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest

os.environ.setdefault("DB_PATH", os.path.join(tempfile.mkdtemp(prefix="dispensa_test_"), "dispensa.db"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "dispensa_manager"))

import app as modulo  # noqa: E402


@unittest.skipUnless(shutil.which("openssl"), "manca openssl")
class Certificato(unittest.TestCase):
    def setUp(self):
        from cheroot import wsgi
        from cheroot.ssl.builtin import BuiltinSSLAdapter
        self.dir = tempfile.mkdtemp(prefix="dispensa_cert_")
        self.cert, self.key = os.path.join(self.dir, "fullchain.pem"), os.path.join(self.dir, "privkey.pem")
        self.primo = self.crea(self.cert, self.key)
        self.firma = modulo._firma_certificato(self.cert, self.key)
        self.server = wsgi.Server(("127.0.0.1", 0), lambda env, start: (start("200 OK", []), [b"ok"])[1], numthreads=2)
        self.server.ssl_adapter = BuiltinSSLAdapter(self.cert, self.key)
        self.server.prepare()
        threading.Thread(target=self.server.serve, daemon=True).start()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.addCleanup(self.server.stop)

    def crea(self, cert, key):
        env = {**os.environ, "MSYS_NO_PATHCONV": "1"}
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=localhost",
                        "-keyout", key, "-out", cert], check=True, capture_output=True, env=env)
        with open(cert) as f:
            return hashlib.sha256(ssl.PEM_cert_to_DER_cert(f.read())).hexdigest()

    def servito(self):
        pem = ssl.get_server_certificate(self.server.bind_addr[:2], timeout=5)
        return hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()

    def ricarica(self):
        self.firma = modulo._ricarica_certificato(self.server, self.cert, self.key, self.firma)

    def test_rinnovo_senza_riavvio(self):
        self.assertEqual(self.servito(), self.primo)
        secondo = self.crea(self.cert, self.key)
        self.assertNotEqual(secondo, self.primo)
        self.assertEqual(self.servito(), self.primo)         # finche' non si ricontrolla
        self.ricarica()
        self.assertEqual(self.servito(), secondo)

    def test_file_invariati_non_si_ricarica(self):
        prima = self.server.ssl_adapter
        self.ricarica()
        self.assertIs(self.server.ssl_adapter, prima)

    def test_rinnovo_a_meta_resta_il_vecchio_poi_si_riprova(self):
        altra = os.path.join(self.dir, "nuova.pem")
        secondo = self.crea(self.cert, altra)                # certificato nuovo, chiave ancora vecchia
        with self.assertLogs(modulo.logger, "WARNING"):
            self.ricarica()
        self.assertEqual(self.servito(), self.primo)
        shutil.move(altra, self.key)
        self.ricarica()
        self.assertEqual(self.servito(), secondo)

    def test_file_mancante_non_ferma_niente(self):
        os.remove(self.cert)
        with self.assertLogs(modulo.logger, "WARNING"):
            self.ricarica()
        self.assertEqual(self.servito(), self.primo)


if __name__ == "__main__":
    unittest.main()
