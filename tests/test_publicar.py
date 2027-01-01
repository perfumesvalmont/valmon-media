import datetime as dt, json, os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import publicar as p

AHORA = dt.datetime(2027, 1, 2, 15, 0, tzinfo=dt.timezone.utc)
ENV = {"META_TOKEN": "t", "IG_USER_ID": "ig", "FB_PAGE_ID": "fb"}

class T(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp()); self.llamadas = []; self.falla = None
        for m in (mock.patch.object(p, "RAIZ", self.d), mock.patch.object(p, "ESPERA", 0),
                  mock.patch.object(p, "pedir", self.api), mock.patch.dict(os.environ, ENV)):
            m.start(); self.addCleanup(m.stop)
        os.environ.pop("GITHUB_ACTIONS", None)
    def api(self, url, datos=None, cab=None):
        self.llamadas.append((url, datos))
        if self.falla and self.falla in url: raise p.Fallo("x")
        if "status_code" in url: return {"status_code": "FINISHED"}
        return {"id": "1", "access_token": "k", "video_id": "2", "upload_url": "https://up", "success": True, "post_id": "9"}
    def ir(self, items, estado=None):
        (self.d/"cola.json").write_text(json.dumps(items))
        (self.d/"estado.json").write_text(json.dumps(estado or {}))
        return p.correr(AHORA)
    def est(self): return json.loads((self.d/"estado.json").read_text())
    def item(self, **k):
        return {"id":"a","tipo":"historia","archivo":"h.jpg","redes":["instagram","facebook"],
                "cuando":"2027-01-02T11:50:00-03:00","aprobado":True, **k}
    def confirmaciones(self): return [u for u, _ in self.llamadas if "media_publish" in u or "photo_stories" in u]
    def test_publica_y_no_repite(self):
        self.assertEqual(self.ir([self.item()]), 0); self.assertEqual(len(self.confirmaciones()), 2)
        self.assertEqual(p.correr(AHORA), 0); self.assertEqual(len(self.confirmaciones()), 2)
    def test_reel(self):
        self.ir([self.item(tipo="reel", archivo="r.mp4", texto="hola")])
        d = [x for _, x in self.llamadas if x]
        self.assertTrue(any(x.get("caption") == "hola" for x in d) and any(x.get("description") == "hola" for x in d))
    def test_sin_aprobar_o_futuro(self):
        self.ir([self.item(aprobado=False), self.item(id="b", cuando="2027-01-02T13:00:00-03:00")])
        self.assertEqual(self.llamadas, [])
    def test_vencido(self):
        self.assertEqual(self.ir([self.item(cuando="2027-01-01T10:00:00-03:00")]), 2); self.assertEqual(self.llamadas, [])
    def test_corte_no_duplica(self):
        self.ir([self.item(redes=["instagram"])], {"a:instagram": {"estado": "intento"}})
        self.assertEqual(self.llamadas, []); self.assertEqual(self.est()["a:instagram"]["estado"], "revisar")
    def test_error_al_confirmar_no_reintenta(self):
        self.falla = "media_publish"; self.ir([self.item(redes=["instagram"])]); n = len(self.llamadas)
        p.correr(AHORA); self.assertEqual(len(self.llamadas), n); self.assertEqual(self.est()["a:instagram"]["estado"], "revisar")
    def web(self, html):
        r = mock.Mock(); r.read.return_value = html.encode(); return mock.patch("urllib.request.urlopen", return_value=r)
    def test_stock(self):
        pr = {"url": "https://x", "precio": 57500}
        for html, e in (('"price":57500,"availability":"https://schema.org/InStock"', "publicado"),
                        ('"price":57500,"availability":"https://schema.org/OutOfStock"', "frenado"),
                        ('"price":60000,"availability":"https://schema.org/InStock"', "frenado"), ("nada", "fallo")):
            with self.web(html): self.ir([self.item(producto=pr, redes=["instagram"])])
            self.assertEqual(self.est()["a:instagram"]["estado"], e)
    def test_stock_varios_sin_precio(self):
        prs = [{"url": "https://x/uno/"}, {"url": "https://x/dos/"}]
        for est2, e in (("InStock", "publicado"), ("OutOfStock", "frenado")):
            rs = [mock.Mock(**{"read.return_value": f'"price":1,"availability":"https://schema.org/{a}"'.encode()}) for a in ("InStock", est2)]
            with mock.patch("urllib.request.urlopen", side_effect=rs): self.ir([self.item(producto=prs, redes=["instagram"])])
            self.assertEqual(self.est()["a:instagram"]["estado"], e)
    def test_comentario_no_rompe(self):
        self.ir([self.item(tipo="reel", archivo="r.mp4", texto="t", comentario="c")])
        self.assertEqual(sum("/comments" in u for u, _ in self.llamadas), 2)
        self.falla = "/comments"; self.assertEqual(self.ir([self.item(tipo="reel", archivo="r.mp4", texto="t", comentario="c")]), 0)
        e = self.est()["a:instagram"]; self.assertEqual(e["estado"], "publicado"); self.assertIn("a mano", e["comentario"])
    def test_youtube(self):
        pedidos = []
        def abre(q, t=0):
            pedidos.append(q); r = mock.Mock(headers={"Location": "https://sube"})
            r.read.return_value = b'{"access_token":"k","id":"vid"}'; return r
        it = self.item(tipo="reel", archivo="r.mp4", texto="t", titulo="T", redes=["youtube"])
        self.assertEqual(self.ir([it]), 1); self.assertEqual(self.est()["a:youtube"]["estado"], "fallo")
        with mock.patch.dict(os.environ, {"YT_CLIENT_ID": "a", "YT_CLIENT_SECRET": "b", "YT_REFRESH_TOKEN": "c"}), mock.patch.object(p, "abrir", abre):
            self.assertEqual(self.ir([it]), 0); p.correr(AHORA)
        self.assertEqual(self.est()["a:youtube"]["detalle"], "vid")
        self.assertEqual(sum(q.get_method() == "PUT" for q in pedidos), 1)
        m = json.loads(pedidos[2].data); self.assertFalse(m["status"]["selfDeclaredMadeForKids"]); self.assertEqual(m["snippet"]["title"], "T")
unittest.main()
