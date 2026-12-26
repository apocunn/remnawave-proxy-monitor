import asyncio, base64, contextlib, copy, html, json, os, statistics, tempfile, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit
import httpx

E = os.environ.get
SUB_URL = E("SUB_URL"); GEMINI_KEY = E("GEMINI_API_KEY")
RW_URL = E("RW_URL", "").rstrip("/"); RW_TOKEN = E("RW_TOKEN")
TAGS = {t.strip() for t in E("PROXY_TAGS", "gemini-bypass").split(",") if t.strip()}
P6_KEY = E("PROXY6_KEY"); COUNTRIES = [c.strip().lower() for c in E("PROXY_COUNTRIES", "de,nl,us").split(",") if c.strip()]
PERIOD = int(E("PROXY_PERIOD", "14")); VERSION = int(E("PROXY_VERSION", "4"))
MAX_PRICE = float(E("MAX_PRICE", "150")); MAX_BUYS = int(E("MAX_BUYS_PER_DAY", "2"))
FAIL_CYCLES = int(E("FAIL_CYCLES", "2")); INTERVAL = int(E("INTERVAL", "300"))
DRY_RUN = E("DRY_RUN", "true").lower() != "false"
PROXY_MODE = E("PROXY_MODE", "shared").strip().lower()  # shared | per_profile
REUSE = E("REUSE_OWNED", "true").lower() != "false"
TG_TOKEN = E("TG_TOKEN"); TG_CHAT = E("TG_CHAT_ID"); TG_ADMIN = E("TG_ADMIN_ID")
TG_PROXY = E("TG_PROXY") or None
TZ_OFFSET = float(E("TZ_OFFSET", "7"))  # часы от UTC для времени в канале
STATE = Path(E("STATE_DIR", "/data")) / "state.json"
GEMINI = "https://generativelanguage.googleapis.com/v1beta/models"
PING_URL = "https://cp.cloudflare.com/generate_204"

state = {"msg_id": None, "fails": {}, "buys": [], "pending": {},
         "good_links": [], "p6_proxies": []}

def save():
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace(STATE)

# ---------- Telegram ----------
async def reachable(proxy):
    try:
        async with httpx.AsyncClient(proxy=proxy, timeout=10) as c:
            await c.get("https://api.telegram.org")
        return True
    except Exception:
        return False

@contextlib.asynccontextmanager
async def tg_route():
    """Рабочий VPN -> купленные прокси -> TG_PROXY -> напрямую."""
    for link in state["good_links"][:3]:
        ctx = tunnel(link, 20999)
        try:
            proxy = await ctx.__aenter__()
        except Exception:
            continue
        try:
            if await reachable(proxy):
                yield proxy
                return
        finally:
            await ctx.__aexit__(None, None, None)
    try:
        owned = (await p6("getproxy", state="active"))["list"]
        owned = list(owned.values()) if isinstance(owned, dict) else owned
        state["p6_proxies"] = [proxy_url(x["host"], x["port"], x["user"], x["pass"])
                               for x in owned if str(x.get("version")) != "5"]
    except Exception as e:
        print("proxy6:", e)  # берем сохраненный список
    for proxy in [*state["p6_proxies"], TG_PROXY, None]:
        if await reachable(proxy):
            yield proxy
            return
    raise RuntimeError("Telegram недоступен ни одним способом")

async def tg(method, **data):
    async with tg_route() as proxy:
        async with httpx.AsyncClient(proxy=proxy, timeout=30) as c:
            try:
                r = await c.post(f"https://api.telegram.org/bot{TG_TOKEN}/{method}", json=data)
                return r.json()
            except Exception as e:  # в URL токен, не выводим
                raise RuntimeError(f"telegram: {type(e).__name__}") from None

async def alert(text):
    print("ALERT:", text, flush=True)
    if TG_ADMIN:
        try: await tg("sendMessage", chat_id=TG_ADMIN, text=text[:4000])
        except Exception as e: print("tg:", e)

async def publish(text):
    base = dict(chat_id=TG_CHAT, text=text[:4000], parse_mode="HTML")
    if state["msg_id"]:
        r = await tg("editMessageText", message_id=state["msg_id"], **base)
        desc = r.get("description", "").lower()
        if r.get("ok") or "not modified" in desc:
            return
        print(f"tg edit failed (msg_id={state['msg_id']}): {r}", flush=True)
        # Если сообщение удалено или недоступно для редактирования — сбрасываем и шлём новое
        if any(err in desc for err in ("not found", "can't be edited", "message_id_invalid")):
            state["msg_id"] = None
            save()
        else:
            return

    r = await tg("sendMessage", **base)
    if r.get("ok"):
        state["msg_id"] = r["result"]["message_id"]
        save()
        await tg("pinChatMessage", chat_id=TG_CHAT, message_id=state["msg_id"],
                 disable_notification=True)
    else:
        print(f"tg send failed: {r}", flush=True)

# ---------- Проверки ----------
async def probe(proxy):
    """3 попытки каждой проверки через заданный прокси."""
    pings, gem, google, yt = [], [], 0, 0
    async with httpx.AsyncClient(proxy=proxy, timeout=12) as c:
        for _ in range(3):
            try:
                t = time.monotonic()
                if (await c.get(PING_URL)).status_code == 204:
                    pings.append((time.monotonic() - t) * 1000)
            except Exception: pass
            try:
                r = await c.get(GEMINI, headers={"x-goog-api-key": GEMINI_KEY})
                if r.status_code == 200: gem.append("ok")
                elif "location is not supported" in r.text: gem.append("region")
                else: gem.append(f"http{r.status_code}")  # ключ/квота: не повод покупать
            except Exception: gem.append("net")
            try:
                r = await c.get("https://www.google.com/search?q=weather")
                google += (r.status_code == 200 or
                           "consent.google" in r.headers.get("location", ""))
            except Exception: pass
            try: yt += (await c.get("https://www.youtube.com/generate_204")).status_code == 204
            except Exception: pass
            await asyncio.sleep(1)
    if "ok" in gem: g = "ok"
    elif "region" in gem: g = "region"
    elif all(x == "net" for x in gem): g = "net"
    else: g = "unknown"
    return {"up": len(pings), "ping": round(statistics.median(pings)) if pings else None,
            "gemini": g, "google": google, "yt": yt}

def hy2_outbound(u, q):
    tls = {"enabled": True, "server_name": q.get("sni", u.hostname)}
    if q.get("alpn"): tls["alpn"] = q["alpn"].split(",")
    o = {"server": u.hostname, "server_port": u.port or 443, "tls": tls}
    o.update(type="hysteria2", password=unquote(u.netloc.rsplit("@", 1)[0]))
    tls["insecure"] = q.get("insecure") == "1"
    if q.get("obfs"):
        o["obfs"] = {"type": q["obfs"], "password": q.get("obfs-password", "")}
    return o

def vless_outbound(u, q):
    # VLESS проверяем через Xray: sing-box не проходит Reality на новых серверах
    user = {"id": unquote(u.username), "encryption": q.get("encryption", "none")}
    if q.get("flow"): user["flow"] = q["flow"]
    net = q.get("type", "tcp")
    stream = {"network": net, "security": q.get("security", "none")}
    sni, fp = q.get("sni", u.hostname), q.get("fp", "chrome")
    if stream["security"] == "reality":
        stream["realitySettings"] = {"serverName": sni, "fingerprint": fp,
            "publicKey": q["pbk"], "shortId": q.get("sid", ""), "spiderX": q.get("spx", "/")}
        if q.get("pqv"): stream["realitySettings"]["mldsa65Verify"] = q["pqv"]
    elif stream["security"] == "tls":
        stream["tlsSettings"] = {"serverName": sni, "fingerprint": fp}
    if net in ("ws", "xhttp"):
        opts = {"path": q.get("path", "/"), "host": q.get("host", "")}
        if net == "xhttp": opts["mode"] = q.get("mode", "auto")
        stream[f"{net}Settings"] = opts
    elif net == "grpc":
        stream["grpcSettings"] = {"serviceName": q.get("serviceName", "")}
    return {"protocol": "vless", "streamSettings": stream,
            "settings": {"address": u.hostname, "port": u.port or 443, **user}}

def client(link, port):
    """Команда и конфиг клиента для одной ссылки."""
    u = urlsplit(link)
    q = {k: v[0] for k, v in parse_qs(u.query).items()}
    if u.scheme == "vless":
        return "xray", {"log": {"loglevel": "none"},
            "inbounds": [{"listen": "127.0.0.1", "port": port, "protocol": "socks"}],
            "outbounds": [vless_outbound(u, q)]}
    return "sing-box", {"log": {"level": "error"},
        "dns": {"servers": [{"type": "local", "tag": "local"}]},
        "inbounds": [{"type": "mixed", "listen": "127.0.0.1", "listen_port": port}],
        "outbounds": [hy2_outbound(u, q)],
        "route": {"default_domain_resolver": "local"}}

@contextlib.asynccontextmanager
async def tunnel(link, port):
    proc, path = None, None
    try:
        binary, cfg = client(link, port)
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(cfg, f); path = f.name
        proc = await asyncio.create_subprocess_exec(binary, "run", "-c", path,
            stdout=asyncio.subprocess.DEVNULL if binary == "xray" else None)
        await asyncio.sleep(1.5)
        if proc.returncode is not None: raise RuntimeError(f"{binary} не запустился")
        yield f"socks5h://127.0.0.1:{port}"
    finally:
        if proc and proc.returncode is None:
            proc.terminate(); await proc.wait()
        if path: os.unlink(path)

async def check_link(i, link, sem):
    name = unquote(urlsplit(link).fragment) or f"Сервер {i+1}"
    async with sem:
        try:
            async with tunnel(link, 21000 + i) as proxy:
                return name, await probe(proxy)
        except Exception as e:
            print(name, type(e).__name__, e)
            return name, None

async def subscription():
    headers = {"User-Agent": "v2rayN/7.0", "x-hwid": "vpn-monitor"}
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as c:
            r = await c.get(SUB_URL, headers=headers)
    except Exception as e:  # в URL токен подписки, не выводим
        raise RuntimeError(f"подписка: {type(e).__name__}") from None
    if not r.is_success: raise RuntimeError(f"подписка: HTTP {r.status_code}")
    body = r.text.strip()
    if "://" not in body:
        body = base64.b64decode(body + "=" * (-len(body) % 4)).decode()
    links = [l.strip() for l in body.splitlines()
             if l.startswith(("vless://", "hysteria2://", "hy2://"))]
    if not links: raise RuntimeError("в подписке нет ссылок vless/hysteria2")
    return links

# ---------- Remnawave ----------
def rw():
    return httpx.AsyncClient(base_url=RW_URL, timeout=60,
                             headers={"Authorization": f"Bearer {RW_TOKEN}"})

async def profiles():
    async with rw() as c:
        r = await c.get("/api/config-profiles"); r.raise_for_status()
    return r.json()["response"]["configProfiles"]

def servers(config):
    """(ключ, словарь сервера) для всех прокси-outbound с нашими тегами."""
    for o in config.get("outbounds", []):
        if o.get("tag") in TAGS and o.get("protocol") in ("socks", "http"):
            s = o["settings"]
            s = s["servers"][0] if "servers" in s else s
            yield f'{s["address"]}:{s["port"]}', s

def creds(s):
    u = s.get("users", [s])[0]
    return u.get("user", ""), u.get("pass", "")

def proxy_url(host, port, user, pwd):
    return f"socks5h://{quote(user, safe='')}:{quote(pwd, safe='')}@{host}:{port}"

async def apply(old_key, new, uuid=None):
    for p in await profiles():  # свежая копия, чтобы не затереть ручные правки
        if uuid and p["uuid"] != uuid: continue
        cfg = copy.deepcopy(p["config"]); hit = False
        for key, s in list(servers(cfg)):
            if key != old_key: continue
            s["address"], s["port"] = new["host"], int(new["port"])
            target = s["users"][0] if s.get("users") else s
            target["user"], target["pass"] = new["user"], new["pass"]
            hit = True
        if not hit: continue
        backup = STATE.parent / f'backup-{p["uuid"]}-{int(time.time())}.json'
        backup.write_text(json.dumps(p["config"]))
        async with rw() as c:
            r = await c.patch("/api/config-profiles", json={"uuid": p["uuid"], "config": cfg})
            r.raise_for_status()
        await alert(f'✅ Профиль {p["name"]}: прокси заменён')
        await asyncio.sleep(30)  # каждая запись перезапускает Xray на нодах

# ---------- proxy6 ----------
async def p6(method, **params):
    async with httpx.AsyncClient(timeout=30) as c:
        try:
            r = await c.get(f"https://px6.link/api/{P6_KEY}/{method}/", params=params)
            data = r.json()
        except Exception as e:  # не выводим URL: в нём ключ
            raise RuntimeError(f"proxy6 {method}: {type(e).__name__}") from None
    await asyncio.sleep(0.4)  # лимит 3 запроса в секунду
    if data.get("status") != "yes":
        raise RuntimeError(f'proxy6 {method}: {data.get("error")}')
    return data

async def buy():
    state["buys"] = [t for t in state["buys"] if t > time.time() - 86400]
    if len(state["buys"]) >= MAX_BUYS: raise RuntimeError("достигнут лимит покупок за сутки")
    price = await p6("getprice", count=1, period=PERIOD, version=VERSION)
    if float(price["price"]) > MAX_PRICE: raise RuntimeError(f'цена {price["price"]} выше MAX_PRICE')
    # чередуем страны, чтобы не застрять на одной плохой
    n = len(state["buys"])
    for country in COUNTRIES[n % len(COUNTRIES):] + COUNTRIES[:n % len(COUNTRIES)]:
        if int((await p6("getcount", country=country, version=VERSION))["count"]) < 1: continue
        state["buys"].append(time.time()); save()  # учитываем ДО покупки
        r = await p6("buy", count=1, period=PERIOD, country=country,
                     version=VERSION, descr="autovpn")
        return next(iter(r["list"].values()))
    raise RuntimeError("нет прокси в выбранных странах")

def key_of(x):
    return f'{x["host"]}:{x["port"]}'

async def works(x):
    return (await probe(proxy_url(x["host"], x["port"], x["user"], x["pass"])))["gemini"]

async def spare(exclude):
    """Уже купленный активный прокси из нужных стран, через который работает Gemini."""
    owned = (await p6("getproxy", state="active"))["list"]
    owned = list(owned.values()) if isinstance(owned, dict) else owned
    for x in sorted(owned, key=lambda x: -int(x["unixtime_end"])):
        if (key_of(x) in exclude or str(x.get("version")) == "5"
                or x.get("country") not in COUNTRIES
                or int(x["unixtime_end"]) - time.time() < 86400):
            continue
        res = await works(x)
        print(f"запасной {key_of(x)}: {res}", flush=True)
        if res == "ok": return x

async def replace_one(old_key, uuid, label, taken):
    slot = f'{old_key}|{uuid or "*"}'
    used = {k for p in await profiles() for k, _ in servers(p["config"])}
    # в режиме per_profile берем только прокси, которых нет ни в одном профиле
    exclude = {old_key} | (used | taken if PROXY_MODE == "per_profile" else set())
    new = state["pending"].get(slot)
    if not new and REUSE: new = await spare(exclude)
    if not new:
        if DRY_RUN:
            await alert(f"DRY_RUN: купил бы прокси вместо {old_key} ({label})")
            return False
        new = await buy()
        state["pending"][slot] = new; save()
        await alert(f"🛒 Куплен прокси {key_of(new)}")
        await asyncio.sleep(60)
    res = await works(new)
    if res != "ok":
        if res in ("region", "net"): state["pending"].pop(slot, None); save()
        await alert(f"❌ Прокси {key_of(new)} не прошел проверку: {res}")
        return False
    taken.add(key_of(new))
    if DRY_RUN:
        await alert(f"DRY_RUN: подставил бы {key_of(new)} вместо {old_key} ({label})")
        return False
    await apply(old_key, new, uuid)
    state["pending"].pop(slot, None); save()
    return True

async def replace(old_key):
    if PROXY_MODE == "per_profile":
        targets = [(p["uuid"], p["name"]) for p in await profiles()
                   if any(k == old_key for k, _ in servers(p["config"]))]
    else:
        targets = [(None, "все профили")]
    taken, done = set(), []
    for uuid, label in targets:
        done.append(await replace_one(old_key, uuid, label, taken))
    if all(done): state["fails"].pop(old_key, None); save()

async def check_proxies():
    found = {}
    for p in await profiles():
        for key, s in servers(p["config"]):
            found[key] = (s["address"], s["port"], *creds(s))
    if not found: return await alert("В профилях нет outbound с тегами из PROXY_TAGS")
    owned = (await p6("getproxy"))["list"]
    owned = list(owned.values()) if isinstance(owned, dict) else owned
    by_key = {f'{x["host"]}:{x["port"]}': x for x in owned}
    print(f"proxy6: всего прокси {len(owned)}", flush=True)
    for x in sorted(owned, key=lambda x: int(x["unixtime_end"])):
        key = f'{x["host"]}:{x["port"]}'
        days = (int(x["unixtime_end"]) - time.time()) / 86400
        status = f"осталось {days:.1f} дн." if days > 0 else "ЗАКОНЧИЛСЯ"
        if str(x.get("active")) != "1" and days > 0: status += ", не активен"
        used = " [в профилях]" if key in found else ""
        print(f'  id={x["id"]} {key} {x.get("country", "?")} v{x.get("version", "?")} '
              f'до {x["date_end"]} ({status}) {x.get("descr", "")}{used}', flush=True)
    for key, args in found.items():
        res = await probe(proxy_url(*args))
        bad = res["gemini"] in ("region", "net")
        info = by_key.get(key)
        left = (int(info["unixtime_end"]) - time.time()) if info else None
        if res["gemini"] == "unknown":
            await alert(f"Gemini через {key} не проверен: смотрите API-ключ и квоту")
            continue
        if left is not None and left <= 0: bad = True
        if not bad:
            state["fails"].pop(key, None)
            if left is not None and left < 86400:
                if DRY_RUN: await alert(f"DRY_RUN: продлил бы {key}")
                else:
                    price = await p6("getprice", count=1, period=PERIOD, version=info["version"])
                    if float(price["price"]) > MAX_PRICE:
                        await alert(f'Прокси {key} не продлён: цена {price["price"]} выше MAX_PRICE')
                        continue
                    await p6("prolong", period=PERIOD, ids=info["id"])
                    await alert(f"🔁 Прокси {key} продлён на {PERIOD} дн.")
            continue
        state["fails"][key] = state["fails"].get(key, 0) + 1; save()
        await alert(f'⚠️ Прокси {key}: {res["gemini"]}, неудач подряд: {state["fails"][key]}')
        if state["fails"][key] >= FAIL_CYCLES:
            try: await replace(key)
            except Exception as e:
                await alert(f"Не удалось заменить {key}: {str(e)[:300]}")

# ---------- Сообщение в канал ----------
def render(results):
    lines = ["<b>📡 Статус серверов</b>", ""]
    for name, r in results:
        clean_name = name.replace("#", "")
        if not r or not r["up"]:
            lines.append(f"🔴 <b>{html.escape(clean_name)}</b> — недоступен")
            continue
        g = {"ok": "✅", "region": "❌", "net": "❌"}.get(r["gemini"], "❔")
        goo = "✅" if r["google"] == 3 else ("⚠️" if r["google"] > 0 else "❌")
        yt = "✅" if r["yt"] == 3 else ("⚠️" if r["yt"] > 0 else "❌")
        mark = "🟢" if r["up"] == 3 and r["gemini"] == "ok" else "🟡"
        lines.append(
            f'{mark} <b>{html.escape(clean_name)}</b> — {r["ping"]} мс\n'
            f'      Gemini {g} · Google {goo} · YouTube {yt}'
        )
    now = datetime.now(timezone(timedelta(hours=TZ_OFFSET))).strftime("%d.%m %H:%M")
    return "\n".join(lines + ["", f"<i>Обновлено: {now} (UTC{TZ_OFFSET:+g})</i>"])


async def cycle():
    links = await subscription()
    sem = asyncio.Semaphore(4)
    results = await asyncio.gather(*(check_link(i, l, sem) for i, l in enumerate(links)))
    for name, r in results: print(name, r or "FAIL", flush=True)
    good = [(r["ping"], l) for l, (_, r) in zip(links, results) if r and r["up"]]
    state["good_links"] = [l for _, l in sorted(good)]; save()
    try: await publish(render(results))
    except Exception as e: print("publish error:", type(e).__name__, e, flush=True)  # не мешаем проверке прокси
    # защита: если у самого монитора нет сети, ничего не покупаем
    async with httpx.AsyncClient(timeout=10) as c:
        (await c.get(PING_URL)).raise_for_status()
    await check_proxies()

async def main():
    STATE.parent.mkdir(parents=True, exist_ok=True)
    if STATE.exists(): state.update(json.loads(STATE.read_text()))
    while True:
        try: await cycle()
        except Exception as e: await alert(f"Ошибка цикла: {type(e).__name__}: {str(e)[:300]}")
        save()
        await asyncio.sleep(INTERVAL)

if __name__ == "__main__":
    import logging
    logging.getLogger("httpx").setLevel(logging.WARNING)  # не логировать ключи в URL
    asyncio.run(main())
