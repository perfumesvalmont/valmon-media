"""Publicador de Valmon: Instagram y Facebook con la API oficial de Meta.

Lee cola.json, publica lo que ya venció y anota el resultado en estado.json.
Sin dependencias. La única clave es META_TOKEN y vive solo en GitHub Secrets.

Contra duplicados: antes de publicar se guarda y se sube un "intento". Si una corrida se corta
a la mitad, ese ítem queda "revisar" y NO se repite solo.
"""
import datetime as dt, json, os, re, subprocess, sys, time
import urllib.error, urllib.parse, urllib.request
from pathlib import Path

RAIZ = Path(__file__).resolve().parent
GRAPH = os.environ.get("GRAPH_URL", "https://graph.facebook.com/v24.0")
BASE = "https://raw.githubusercontent.com/perfumesvalmont/valmon-media/main/"
MAX_ATRASO_H = 6
ESPERA = float(os.environ.get("ESPERA_SEG", "10"))


class Fallo(Exception):
    pass


def pedir(url, datos=None, cabeceras=None):
    cuerpo = urllib.parse.urlencode(datos).encode() if datos is not None else None
    r = urllib.request.Request(url, data=cuerpo, headers=cabeceras or {})
    try:
        with urllib.request.urlopen(r, timeout=120) as f:
            return json.loads(f.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read())["error"]["message"]
        except Exception:
            msg = "respuesta no esperada"
        raise Fallo(f"HTTP {e.code}: {msg}") from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise Fallo(f"sin conexión: {getattr(e, 'reason', e)}") from None


_pagina = {}


def clave():
    """La clave de la página se pide a Meta con la del usuario técnico; nunca se guarda ni se imprime."""
    if "k" not in _pagina:
        r = pedir(f"{GRAPH}/{os.environ['FB_PAGE_ID']}?fields=access_token", None,
                  {"Authorization": "Bearer " + os.environ["META_TOKEN"].strip()})
        if not r.get("access_token"):
            raise Fallo("Meta no dio acceso a la página")
        _pagina["k"] = r["access_token"]
        if os.environ.get("GITHUB_ACTIONS"):
            print("::add-mask::" + r["access_token"], flush=True)
    return _pagina["k"]


def token():
    return {"Authorization": "Bearer " + clave()}


def probar():
    """Controla la conexión sin publicar nada."""
    p = pedir(f"{GRAPH}/{os.environ['FB_PAGE_ID']}?fields=name", None, token())
    i = pedir(f"{GRAPH}/{os.environ['IG_USER_ID']}?fields=username", None, token())
    c = pedir(f"{GRAPH}/{os.environ['IG_USER_ID']}/content_publishing_limit?fields=quota_usage,config", None, token())
    print("Facebook:", p["name"], "| Instagram:", i["username"], "| cupo:", json.dumps(c.get("data")))


def post(ruta, **d):
    return pedir(f"{GRAPH}/{ruta}", d, token())


def hay_stock(p):
    """True si la web dice que hay stock y el precio es el del diseño."""
    r = urllib.request.Request(p["url"], headers={"User-Agent": "Mozilla/5.0 ValmonPublicador"})
    try:
        html = urllib.request.urlopen(r, timeout=60).read().decode("utf8", "replace")
    except Exception as e:
        raise Fallo(f"no pude leer el stock: {e}") from None
    disp = re.search(r'"availability"\s*:\s*"[^"]*/(\w+)"', html)
    precio = re.search(r'"price"\s*:\s*"?([\d.]+)', html)
    if not disp or not precio:
        raise Fallo("la web no muestra stock o precio")
    if disp[1] != "InStock":
        return False, "sin stock"
    if p.get("precio") and float(precio[1]) != float(p["precio"]):
        return False, f"cambió el precio a {precio[1]}"
    return True, ""


def preparar_ig(it):
    d = {"media_type": "STORIES" if it["tipo"] == "historia" else "REELS"}
    d["video_url" if it["archivo"].endswith(".mp4") else "image_url"] = BASE + it["archivo"]
    if it["tipo"] == "reel":
        d["caption"] = it["texto"]
        if it.get("portada"):
            d["cover_url"] = BASE + it["portada"]
    c = post(f"{os.environ['IG_USER_ID']}/media", **d)["id"]
    for _ in range(40):
        e = pedir(f"{GRAPH}/{c}?fields=status_code,status", None, token())
        if e["status_code"] == "FINISHED":
            return c
        if e["status_code"] in ("ERROR", "EXPIRED"):
            raise Fallo(f"Instagram rechazó el archivo: {e.get('status')}")
        time.sleep(ESPERA)
    raise Fallo("Instagram no terminó de procesar el archivo")


def confirmar_ig(it, c):
    return post(f"{os.environ['IG_USER_ID']}/media_publish", creation_id=c)["id"]


def preparar_fb(it):
    pag = os.environ["FB_PAGE_ID"]
    if it["archivo"].endswith(".jpg"):
        return post(f"{pag}/photos", url=BASE + it["archivo"], published="false")["id"]
    borde = "video_stories" if it["tipo"] == "historia" else "video_reels"
    v = post(f"{pag}/{borde}", upload_phase="start")
    pedir(v["upload_url"], {}, {"Authorization": "OAuth " + clave(),
                                "file_url": BASE + it["archivo"]})
    return v["video_id"]


def confirmar_fb(it, c):
    pag = os.environ["FB_PAGE_ID"]
    if it["archivo"].endswith(".jpg"):
        r = post(f"{pag}/photo_stories", photo_id=c)
    elif it["tipo"] == "historia":
        r = post(f"{pag}/video_stories", upload_phase="finish", video_id=c)
    else:
        r = post(f"{pag}/video_reels", upload_phase="finish", video_id=c,
                 video_state="PUBLISHED", description=it["texto"])
    if not r.get("success", True):
        raise Fallo("Facebook no confirmó la publicación")
    return r.get("post_id", c)


YT = "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status"


def abrir(req, t=600):
    """Pedido directo para YouTube: nunca muestra claves, solo el motivo que da Google."""
    try:
        return urllib.request.urlopen(req, timeout=t)
    except urllib.error.HTTPError as e:
        try:
            d = json.loads(e.read()); m = d["error"]
            m = m["message"] if isinstance(m, dict) else f"{m} {d.get('error_description', '')}"
        except Exception:
            m = "respuesta no esperada"
        raise Fallo(f"YouTube HTTP {e.code}: {m}") from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise Fallo(f"YouTube sin conexión: {getattr(e, 'reason', e)}") from None


def clave_yt():
    faltan = [k for k in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN") if not os.environ.get(k, "").strip()]
    if faltan:
        raise Fallo("faltan en GitHub Secrets: " + ", ".join(faltan))
    d = {"client_id": os.environ["YT_CLIENT_ID"].strip(), "client_secret": os.environ["YT_CLIENT_SECRET"].strip(),
         "refresh_token": os.environ["YT_REFRESH_TOKEN"].strip(), "grant_type": "refresh_token"}
    k = json.loads(abrir(urllib.request.Request("https://oauth2.googleapis.com/token", urllib.parse.urlencode(d).encode()), 60).read())["access_token"]
    if os.environ.get("GITHUB_ACTIONS"):
        print("::add-mask::" + k, flush=True)
    return k


def preparar_yt(it):
    """Baja el reel y abre la subida; todavía no crea ningún video en el canal."""
    k = clave_yt()
    video = abrir(urllib.request.Request(BASE + it["archivo"])).read()
    meta = {"snippet": {"title": it["titulo"], "description": it["texto"], "categoryId": "22", "defaultLanguage": "es"},
            "status": {"privacyStatus": it.get("privacidad", "public"), "selfDeclaredMadeForKids": False}}
    q = urllib.request.Request(YT, json.dumps(meta).encode(), {
        "Authorization": "Bearer " + k, "Content-Type": "application/json; charset=UTF-8",
        "X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(len(video))})
    it["_yt"] = (abrir(q, 60).headers["Location"], video)
    return "subida abierta"


def confirmar_yt(it, c):
    url, video = it.pop("_yt")
    v = json.loads(abrir(urllib.request.Request(url, video, {"Content-Type": "video/mp4"}, method="PUT")).read())
    return v["id"]


REDES = {"instagram": (preparar_ig, confirmar_ig), "facebook": (preparar_fb, confirmar_fb), "youtube": (preparar_yt, confirmar_yt)}


def guardar(estado):
    (RAIZ / "estado.json").write_text(json.dumps(estado, indent=1, ensure_ascii=False) + "\n", "utf8")
    if os.environ.get("GITHUB_ACTIONS"):
        g = lambda *a: subprocess.run(["git", "-C", str(RAIZ), *a], check=True)
        g("add", "estado.json")
        if subprocess.run(["git", "-C", str(RAIZ), "diff", "--cached", "--quiet"]).returncode:
            g("commit", "-qm", "Estado de publicaciones")
            g("pull", "-q", "--rebase")
            g("push", "-q")


def correr(ahora=None):
    ahora = ahora or dt.datetime.now(dt.timezone.utc)
    cola = json.loads((RAIZ / "cola.json").read_text("utf8"))
    estado = json.loads((RAIZ / "estado.json").read_text("utf8"))
    malos = 0
    for it in cola:
        cuando = dt.datetime.fromisoformat(it["cuando"])
        if not it.get("aprobado") or cuando > ahora:
            continue
        for red in it["redes"]:
            k = f"{it['id']}:{red}"
            previo = estado.get(k)
            if previo:
                if previo["estado"] == "intento":
                    previo.update(estado="revisar", detalle="se cortó a mitad: mirar la cuenta antes de repetir")
                    guardar(estado); malos += 1
                continue

            def anotar(e, detalle):
                estado[k] = {"estado": e, "detalle": str(detalle), "hora": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
                guardar(estado); print(k, e, detalle, flush=True)

            if ahora - cuando > dt.timedelta(hours=MAX_ATRASO_H):
                anotar("vencido", f"pasaron más de {MAX_ATRASO_H} h"); malos += 1
                continue
            preparar, confirmar = REDES[red]
            try:
                pr = it.get("producto") or []
                faltan = []
                for q in pr if isinstance(pr, list) else [pr]:
                    ok, motivo = hay_stock(q)
                    if not ok:
                        faltan.append(f"{q['url'].rstrip('/').split('/')[-1]}: {motivo}")
                if faltan:
                    anotar("frenado", "; ".join(faltan))
                    continue
                c = preparar(it)
            except (Fallo, KeyError) as e:
                anotar("fallo", e); malos += 1
                continue
            anotar("intento", c)
            try:
                pub = confirmar(it, c)
                anotar("publicado", pub)
            except (Fallo, KeyError) as e:
                anotar("revisar", e); malos += 1
                continue
            if it.get("comentario") and red != "youtube":  # si falla, el reel ya salió: solo se anota para dejarlo a mano
                try:
                    estado[k]["comentario"] = str(post(f"{pub}/comments", message=it["comentario"])["id"])
                except (Fallo, KeyError) as e:
                    estado[k]["comentario"] = f"a mano: {e}"
                guardar(estado); print(k, "comentario", estado[k]["comentario"], flush=True)
    return malos


if __name__ == "__main__":
    if "probar" in sys.argv:
        try:
            probar()
        except Fallo as e:
            sys.exit(f"No conecta: {e}")
        sys.exit(0)
    sys.exit(1 if correr() else 0)
