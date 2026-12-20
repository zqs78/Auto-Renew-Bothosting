#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os, re, sys, time, random, requests, subprocess, ctypes
from seleniumbase import SB

# 环境变量配置(可以直接私库在双引号里填写)
EMAIL         = os.environ.get("EMAIL") or ""           # 邮箱必填，登录和通知使用
PASSWORD      = os.environ.get("PASSWORD") or ""        # 主用密码登录方式, 失败时才使用,必须填写
TG_CHAT_ID    = os.environ.get("TG_CHAT_ID") or ""      # TG chat id,不填写不通知，需和bot token一起填写生效
TG_BOT_TOKEN  = os.environ.get("TG_BOT_TOKEN") or ""    # TG bot token

BASE_URL = "https://bot-hosting.net"
SHOT_FAILED = os.environ.get("SHOT_FAILED", "failed.png")
ALLOW_DIRECT_FALLBACK = os.environ.get("ALLOW_DIRECT_FALLBACK", "true").lower() == "true"

if not (EMAIL and PASSWORD):
    print("ℹ️ 未配置 EMAIL 和 PASSWORD,脚本终止。")
    sys.exit(1)

# 发送tg通知
def send_telegram_message(message: str):
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        print("⚠️ Telegram 未配置，跳过通知")
        return
    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
    try:
        requests.post(url, json={"chat_id": TG_CHAT_ID, "text": message}, timeout=10)
        print("✅ Telegram 通知已发送")
    except Exception as e:
        print(f"❌ Telegram 发送失败: {e}")

# 通知格式
def format_notification(status: str, extra: str = "", error: str = "", expiry_date: str = "") -> str:
    local_time = time.gmtime(time.time() + 8 * 3600)
    now = time.strftime("%Y-%m-%d %H:%M:%S", local_time)
    if '@' in EMAIL:
        name, domain = EMAIL.split('@', 1)
        if len(name) > 4:
            masked_email = f"{name[:2]}****{name[-2:]}@{domain}"
        else:
            masked_email = f"{name}@{domain}"
    else:
        masked_email = EMAIL[:2] + '****'

    lines = [
        "🇫🇮 Bot-hosting 续期通知",
        "",
        f"{status}",
        f"👤 登录账户: {masked_email}",
    ]
    if expiry_date:
        lines.append(f"📅 到期时间: {expiry_date}")
    if extra:
        lines.append(extra)
    if error:
        lines.append(f"⚠️ 错误信息: {error}")
    lines.append(f"⏱️ 登录时间: {now}")
    return "\n".join(lines)

# ---------- 基础工具 ----------
def js(sb, script, default=None, errors=None):
    try:
        result = sb.execute_script(script)
        return default if result is None else result
    except Exception as e:
        if errors is not None:
            errors.append(f"execute_script: {type(e).__name__}: {e}")
        try:
            result = sb.cdp.evaluate("(function(){ " + script + " })()")
            return default if result is None else result
        except Exception as e2:
            if errors is not None:
                errors.append(f"cdp.evaluate: {type(e2).__name__}: {e2}")
            return default

def snapshot(sb, name=SHOT_FAILED):
    try:
        sb.save_screenshot(name)
        print(f"📸 已保存现场截图: {name}")
    except Exception as e:
        print(f"⚠️ 截图失败: {e}")

# 代理体检：不通就直接把 sing-box 日志打出来，别让报错变成"按钮找不到"
def proxy_preflight(proxy_server: str) -> bool:
    print(f"🔍 代理体检: {proxy_server}")
    for i in range(1, 4):
        try:
            ip = get_current_ip(proxy_server)
            print(f"✅ 代理可用，出口IP: {ip}")
            return True
        except Exception as e:
            print(f"⚠️ 第 {i} 次通过代理取 IP 失败: {type(e).__name__}: {str(e)[:120]}")
            time.sleep(2)
    print("❌ 代理不通。sing-box 日志尾部:")
    try:
        with open("sing-box.log", "r", encoding="utf-8", errors="ignore") as f:
            for line in f.readlines()[-25:]:
                print("   [sing-box] " + line.rstrip())
    except Exception as e:
        print(f"   (读不到 sing-box.log: {e})")
    return False

# Turnstile 定位失败时的现场诊断快照
def diag_turnstile_dom(sb, errors=None):
    snap = js(sb, """
        var out = [];
        var ifr = document.querySelectorAll('iframe');
        out.push('top-doc iframes: ' + ifr.length);
        for (var i = 0; i < ifr.length; i++) {
            var r = ifr[i].getBoundingClientRect();
            out.push('iframe w=' + Math.round(r.width) + ' h=' + Math.round(r.height) + ' src=' + (ifr[i].src || '').slice(0, 90));
        }
        var ts = document.querySelectorAll('[class*="turnstile"], [id*="turnstile"], input[name="cf-turnstile-response"]');
        out.push('turnstile-ish elements: ' + ts.length);
        for (var j = 0; j < ts.length; j++) {
            var rr = ts[j].getBoundingClientRect();
            var cls = (typeof ts[j].className === 'string') ? ts[j].className : (ts[j].getAttribute('class') || '');
            out.push(' - ' + ts[j].tagName + ' class=' + cls + ' w=' + Math.round(rr.width) + ' h=' + Math.round(rr.height));
        }
        out.push('window.turnstile=' + (typeof window.turnstile) + ' readyState=' + document.readyState);
        return out.join('\\n');
    """, "")
    for line in str(snap).splitlines():
        print("   [diag] " + line)
    if errors:
        for err in errors:
            print("   [diag][exec-error] " + str(err)[:200])

# ---------- 页面注入脚本 ----------
# Turnstile token（隐藏域 或 官方 JS 接口），未通过时为空串
# 注意: bot-hosting 的组件没有挂 window.turnstile，真正的 token 只在隐藏域里
TURNSTILE_TOKEN_JS = """
var el = document.querySelector('input[name="cf-turnstile-response"]');
if (el && el.value) return el.value;
try { if (window.turnstile && window.turnstile.getResponse) {
        var t = window.turnstile.getResponse(); if (t) return t; } } catch (e) {}
return '';
"""

TURNSTILE_EXISTS_JS = """
return document.querySelector(
    'input[name="cf-turnstile-response"], iframe[src*="challenges.cloudflare.com"], .cf-turnstile'
) !== null;
"""

PAGE_HEAD_JS = """
var t = (document.body ? document.body.innerText : '') || '';
return {title: document.title || '', url: location.href, head: t.replace(/\\s+/g, ' ').slice(0, 240)};
"""

TS_COORDS_JS = """
function findWidget(root) {
    var els = root.querySelectorAll(
        'iframe[src*="challenges.cloudflare.com"], .cf-turnstile, [id*="cf-chl"]');
    for (var i = 0; i < els.length; i++) {
        var r = els[i].getBoundingClientRect();
        if (r.width > 50 && r.height > 20) return els[i];
    }
    var all = root.querySelectorAll('*');
    for (var j = 0; j < all.length; j++) {
        if (all[j].shadowRoot) {
            var f = findWidget(all[j].shadowRoot);
            if (f) return f;
        }
    }
    return null;
}
function boxFromTokenInput() {
    var el = document.querySelector('input[name="cf-turnstile-response"]');
    var cur = el ? el.parentElement : null;
    for (var k = 0; k < 6 && cur; k++) {
        var r = cur.getBoundingClientRect();
        if (r.width > 100 && r.width < 600 && r.height > 30 && r.height < 140) return cur;
        cur = cur.parentElement;
    }
    return null;
}
var hit = findWidget(document) || boxFromTokenInput();
if (!hit) return null;
var hr = hit.getBoundingClientRect();
return {cx: Math.round(hr.x + 30), cy: Math.round(hr.y + hr.height / 2)};
"""

# Turnstile 脚本异步渲染，轮询等待组件出现
def wait_turnstile_present(sb, timeout=15):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if js(sb, TURNSTILE_EXISTS_JS, False):
            return True
        time.sleep(1)
    return False

def _activate_window():
    if os.name == "nt":
        return

    for cls in ["chrome", "chromium", "Chromium", "Chrome", "google-chrome"]:
        try:
            r = subprocess.run(["xdotool", "search", "--onlyvisible", "--class", cls], capture_output=True, text=True, timeout=3)
            wids = [w for w in r.stdout.strip().split("\n") if w.strip()]
            if wids:
                subprocess.run(["xdotool", "windowactivate", "--sync", wids[0]], timeout=3, stderr=subprocess.DEVNULL)
                time.sleep(0.2)
                return
        except Exception:
            pass
    try:
        subprocess.run(["xdotool", "getactivewindow", "windowactivate"], timeout=3, stderr=subprocess.DEVNULL)
    except Exception:
        pass

def _windows_mouse_click(x: int, y: int):
    try:
        user32 = ctypes.windll.user32
        user32.SetCursorPos(int(x), int(y))
        time.sleep(0.08)
        user32.mouse_event(0x0002, 0, 0, 0, 0)
        time.sleep(0.03)
        user32.mouse_event(0x0004, 0, 0, 0, 0)
    except Exception:
        pass

def _xdotool_click(x: int, y: int):
    if os.name == "nt":
        _windows_mouse_click(x, y)
        return

    _activate_window()
    try:
        subprocess.run(["xdotool", "mousemove", "--sync", str(x), str(y)], timeout=3, stderr=subprocess.DEVNULL)
        time.sleep(0.15)
        subprocess.run(["xdotool", "click", "1"], timeout=2, stderr=subprocess.DEVNULL)
    except Exception:
        os.system(f"xdotool mousemove {x} {y} click 1 2>/dev/null")

def turnstile_token(sb) -> str:
    token = js(sb, TURNSTILE_TOKEN_JS, "")
    return token if isinstance(token, str) else ""

# 关键: 先等不点。Turnstile 在干净出口上 3~8 秒自己会通过，过早点击反而打断自动验证
def wait_turnstile_token(sb, timeout=30, poll=1.5) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if turnstile_token(sb):
            return True
        time.sleep(poll)
    return False

# 坐标兜底点击（xdotool / 系统鼠标），仅在官方 UC 点击不可用时使用
def _click_turnstile_by_coords(sb, locate_timeout=10) -> bool:
    coords = None
    errors = []
    deadline = time.time() + locate_timeout
    while time.time() < deadline:
        coords = js(sb, TS_COORDS_JS, None, errors)
        if coords:
            break
        time.sleep(1)
    if not coords:
        print("⚠️ 无法定位 Turnstile 坐标, 打印现场诊断:")
        diag_turnstile_dom(sb, errors)
        return False

    try:
        wi = js(sb, "return '' + (window.screenX || 0) + '|' + (window.screenY || 0) + '|' +"
                    " window.outerHeight + '|' + window.innerHeight;", "")
        parts = str(wi).split("|")
        sx, sy = int(float(parts[0] or 0)), int(float(parts[1] or 0))
        bar = int(float(parts[2] or 800)) - int(float(parts[3] or 768))
        ax = int(coords["cx"]) + sx
        ay = int(coords["cy"]) + sy + bar
        print(f"🖱️ 底层点击 Turnstile ({ax}, {ay})")
        _xdotool_click(ax, ay)
        return True
    except Exception as e:
        print(f"⚠️ 底层点击失败: {e}")
        return False

# 点击一次验证框：优先 SeleniumBase 官方 UC 点击（pyautogui 真实鼠标，坐标官方换算）
def click_turnstile_once(sb) -> bool:
    fn = getattr(sb, "uc_gui_click_captcha", None)
    if callable(fn):
        try:
            print("🖱️ 调用 uc_gui_click_captcha() ...")
            fn()
            return True
        except Exception as e:
            print(f"⚠️ uc_gui_click_captcha 出错: {e}")

    cdp = getattr(sb, "cdp", None)
    fn = getattr(cdp, "click_captcha", None) if cdp else None
    if callable(fn):
        try:
            print("🖱️ 调用 cdp.click_captcha() ...")
            fn()
            return True
        except Exception as e:
            print(f"⚠️ cdp.click_captcha 出错: {e}")

    return _click_turnstile_by_coords(sb)

# 处理 Turnstile: 先耐心等自动通过 -> 不行再点 -> 点完必须回读 token
def solve_turnstile(sb, tag="Turnstile", wait_first=30, click_rounds=3, wait_after_click=20) -> bool:
    if turnstile_token(sb):
        print(f"✅ {tag} 已通过(token 已在页面上)")
        return True

    print(f"⏳ 等待 {tag} 自动验证(最多 {wait_first}s, 期间不点击)...")
    if wait_turnstile_token(sb, wait_first):
        print(f"✅ {tag} 自动通过(已获取 token)")
        return True

    for i in range(1, click_rounds + 1):
        print(f"🖱️ 第 {i} 次尝试点击 {tag} 验证框...")
        click_turnstile_once(sb)
        if wait_turnstile_token(sb, wait_after_click):
            print(f"✅ {tag} 点击后通过(已获取 token)")
            return True

    print(f"❌ {tag} 未通过：页面一直没有拿到 cf-turnstile-response")
    return False

def handle_turnstile(sb) -> bool:
    print("🛡️ 处理 Turnstile 验证...")
    return solve_turnstile(sb)

def _clean_proxy_url(url: str) -> str:
    u = (url or "").strip()
    while u.endswith("/"):
        u = u[:-1]
    return u

def _socks_scheme(url: str) -> str:
    u = _clean_proxy_url(url)
    for pre in ("socks5://", "socks5h://", "socks://"):
        if u.startswith(pre):
            return "socks5h://" + u[len(pre):]
    return u

# requests 用的代理字典( socks 入口必须用 socks5h:// )
def proxies_for_requests(url: str):
    u = _socks_scheme(url)
    return {"http": u, "https": u}

# Chrome --proxy-server 用的取值: http 入口去掉前缀, socks 入口保留 socks5://
def proxy_for_chrome(url: str) -> str:
    u = _clean_proxy_url(url)
    for pre in ("socks5://", "socks5h://", "socks://"):
        if u.startswith(pre):
            return "socks5://" + u[len(pre):]
    return u.split("://", 1)[-1]

# 获取当前出口ip
def get_current_ip(proxy_server: str = "") -> str:
    proxies = proxies_for_requests(proxy_server) if proxy_server else None
    response = requests.get("https://api.ip.sb/ip", proxies=proxies, timeout=20)
    response.raise_for_status()
    return response.text.strip()

# 时间格式化
def format_countdown(countdown_str: str) -> str:
    try:
        h, m, _ = countdown_str.split(':')
        h = int(h)
        m = int(m)
        if h > 0:
            return f"{h}h{m}min"
        else:
            return f"{m}min"
    except:
        return countdown_str

# 归一化日期为 YYYY/MM/DD
def normalize_date(date_str: str) -> str:
    parts = date_str.split('/')
    if len(parts) == 3:
        if len(parts[2]) == 4:   # MM/DD/YYYY
            return f"{parts[2]}/{int(parts[0]):02d}/{int(parts[1]):02d}"
        if len(parts[0]) == 4:   # YYYY/MM/DD
            return f"{parts[0]}/{int(parts[1]):02d}/{int(parts[2]):02d}"
    return date_str

# 获取过期日期
DATE_RE = r"(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}|\d{1,2}/\d{1,2}/\d{4}|\d{4}-\d{2}-\d{2})"

def extract_expiry_date(page_source: str) -> str:
    patterns = [
        r"[Ee]xpires\s*[:\-]?\s*" + DATE_RE,   # 优先匹配包含 "Expires" 的
        DATE_RE,                                # 兜底匹配
    ]

    for pattern in patterns:
        match = re.search(pattern, page_source)
        if match:
            return normalize_date(match.group(1))

    return None

# 优先从 DOM 的 st-meta 元素提取到期日期 (不依赖页面语言)
def get_expiry_from_dom(sb) -> str:
    for selector in ['span.st-meta', '.st-meta', '[class*="st-meta"]']:
        try:
            if sb.is_element_present(selector):
                match = re.search(DATE_RE, sb.get_text(selector))
                if match:
                    return normalize_date(match.group(1))
        except Exception:
            pass
    return None

# 页面上的报错文案(登录失败时能看到 "Wrong email or password" 之类)
def page_error_text(sb) -> str:
    txt = js(sb, """
        var a = document.querySelector('[role="alert"], .alert');
        return a ? (a.innerText || '') : '';
    """, "")
    if txt:
        return str(txt).strip()
    try:
        body = sb.get_text("main")
        return " ".join(body.split())[:200]
    except Exception:
        return ""

# 登录后等待真正的跳转(站点是客户端跳转, 不能靠固定 sleep)
def wait_login_redirect(sb, timeout=45) -> str:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            url = sb.get_current_url()
        except Exception:
            url = ""
        if "/dash" in url or "/a/" in url:
            return url
        time.sleep(2)
    try:
        return sb.get_current_url()
    except Exception:
        return ""

# 主流程
def main():
    print("#" * 25)
    print("   Bot-hosting 自动续期")
    print("#" * 25)

    IS_PROXY = os.environ.get("IS_PROXY", "false").lower() == "true"
    PROXY_SERVER = os.environ.get("PROXY_SERVER", "").strip() or "http://127.0.0.1:1081"
    HEADLESS = os.environ.get("HEADLESS", "false").lower() == "true"

    sb_kwargs = {"uc": True, "headless": HEADLESS, "locale_code": "en-US"}

    # 先体检代理，再决定浏览器怎么起：代理挂了硬跑只会得到看不懂的报错
    if IS_PROXY:
        if proxy_preflight(PROXY_SERVER):
            chrome_proxy = proxy_for_chrome(PROXY_SERVER)
            print(f"🔗 挂载代理: {PROXY_SERVER}  (Chrome: {chrome_proxy})")
            sb_kwargs["proxy"] = chrome_proxy
        else:
            if not ALLOW_DIRECT_FALLBACK:
                msg = "代理不可用(端口开着但流量被重置)，已中止"
                print("❌ " + msg)
                send_telegram_message(format_notification("❌ 登录失败", error=msg))
                sys.exit(1)
            print("⚠️ 代理不可用，按 ALLOW_DIRECT_FALLBACK=true 改为直连尝试(大概率过不了 Turnstile)")
            IS_PROXY = False
    else:
        print("🍭 未使用代理，直连访问")

    with SB(**sb_kwargs) as sb:
        login_ok = False
        fail_reason = ""

        # 账号密码登录（密码不过期，唯一登录方式；整段兜异常，失败只标记 login_ok=False 走统一失败通知）
        if EMAIL and PASSWORD:
            print("🚀 启动浏览器...")
            try:
                print(f"🌐 访问 {BASE_URL}/login")
                # 关键: 用 UC 模式的 reconnect 打开，加载期间断开 webdriver，避免 CF 直接判定自动化
                sb.uc_open_with_reconnect(f"{BASE_URL}/login", reconnect_time=4)
                sb.wait_for_ready_state_complete()
                sb.sleep(2)

                # 页面/代理体检：连 Continue 按钮都找不到，就不用往下走了
                try:
                    sb.wait_for_element_present('button[type="submit"]', timeout=20)
                except Exception:
                    head = js(sb, PAGE_HEAD_JS, {}) or {}
                    snapshot(sb)
                    raise RuntimeError(
                        f"登录页没渲染出来(URL={head.get('url')}, Title={head.get('title')}, "
                        f"页面文字={head.get('head')})"
                    )

                print("🖱️ 点击 Continue with email")
                sb.click('button[type="submit"]')
                # 等密码步骤渲染出来(轮询 input[type=password]，不硬等 12 秒)
                try:
                    sb.wait_for_element_present('input[type="password"]', timeout=25)
                except Exception:
                    head = js(sb, PAGE_HEAD_JS, {}) or {}
                    snapshot(sb)
                    raise RuntimeError(
                        f"密码步骤没出现(URL={head.get('url')}, 页面文字={head.get('head')})"
                    )
                sb.sleep(1)

                print("📧 填写邮箱...")
                sb.input('input[type="email"]', EMAIL)
                sb.sleep(1)
                print("🔑 填写密码...")
                sb.input('input[type="password"]', PASSWORD)
                sb.sleep(1)

                if wait_turnstile_present(sb, timeout=15):
                    if not handle_turnstile(sb):
                        fail_reason = "Turnstile 验证未通过(页面始终没有 cf-turnstile-response token)"
                        snapshot(sb)
                        raise RuntimeError(fail_reason)
                else:
                    print("ℹ️ 未检测到 Turnstile 组件")

                # 提交前最后确认一次 token，避免"没 token 也提交"
                if js(sb, TURNSTILE_EXISTS_JS, False) and not turnstile_token(sb):
                    fail_reason = "提交前 token 仍为空"
                    snapshot(sb)
                    raise RuntimeError(fail_reason)

                print("🖱️ 提交登录按钮")
                sb.click('button[type="submit"]')

                current_url = wait_login_redirect(sb, timeout=45)
                current_title = sb.get_title()
                print(f"📝 当前URL: {current_url}, Title: {current_title}")

                if "/dash" in current_url and "/login" not in current_url and "error=" not in current_url:
                    login_ok = True
                    print("✅ Password 登录成功,当前已到账单页")
                else:
                    fail_reason = page_error_text(sb) or f"登录未跳转, URL: {current_url}"
                    print(f"❌ Password 登录失败: {fail_reason}")
                    snapshot(sb)
            except Exception as e:
                if not fail_reason:
                    fail_reason = f"{type(e).__name__}: {str(e)[:200]}"
                print(f"❌ Password 登录过程异常: {fail_reason}")
                snapshot(sb)

        if not login_ok:
            send_telegram_message(format_notification("❌ 登录失败", error=fail_reason or "Password 登录失败"))
            return

        # 提取当前到期日期
        sb.sleep(2)
        try:
            page_source = sb.get_page_text() + "\n" + sb.get_page_source()
        except Exception:
            page_source = sb.get_page_source()
        current_expiry = get_expiry_from_dom(sb) or extract_expiry_date(page_source)
        if current_expiry:
            print(f"📅 当前到期日期: {current_expiry}")
        else:
            print("⚠️ 未能提取当前到期日期")

        # 寻找外部续期按钮
        outer_renew_selector = None
        countdown_text = None
        possible_selectors = [
            'type:button("Renew free plan")',
            'button:contains("Renew free plan")',
            '[class*="btn btn-primary btn-sm"]',
        ]

        for selector in possible_selectors:
            try:
                if sb.is_element_visible(selector):
                    button_text = sb.get_text(selector)
                    # "Renew in HH:MM:SS" / "Renewal cooldown HH:MM:SS" 都表示冷却中, 时间为距可续期的剩余时长
                    match = re.search(r"(?:Renew in|Renewal cooldown)\s+(\d{1,2}:\d{2}:\d{2})", button_text, re.I)
                    if match:
                        countdown_text = match.group(1)
                        print(f"⏳ 续期冷却中, 未到续期时间: '{button_text}'")
                        break
                    elif "Renew" in button_text:
                        outer_renew_selector = selector
                        print(f"✅ 续期按钮可用: '{button_text}'")
                        break
            except Exception:
                pass

        # 点击外部续期按钮等待弹窗
        if outer_renew_selector:
            print("🔄 点击外部续期按钮，等待验证窗口...")
            try:
                sb.sleep(2)
                sb.click(outer_renew_selector)
                sb.sleep(15)  # 等待模态框加载，可能因网络因素加载慢
            except Exception as e:
                print(f"❌ 点击外部按钮失败: {e}")
                send_telegram_message(format_notification("❌ 续期失败", error="点击外部续期按钮出错"))
                return

            # 处理弹窗中的 Turnstile
            turnstile_passed = True  # 未检测到 Turnstile 时视为无需验证
            if wait_turnstile_present(sb):
                turnstile_passed = handle_turnstile(sb)
            else:
                print("ℹ️ 未检测到 Turnstile")

            if not turnstile_passed:
                print("❌ Turnstile 验证最终未通过，脚本退出")
                snapshot(sb)
                send_telegram_message(format_notification("❌ 续期失败", error="Turnstile 验证未通过"))
                return

            # 点击续期按钮
            print("⏳ 等待续期按钮可用并点击...")
            time.sleep(5)

            try:
                selector = 'div[role="dialog"] button.btn-primary'
                sb.click(selector, timeout=8)
                print("✅ 已点击续期按钮")
            except Exception as e:
                print(f"续期按钮点击失败: {e}")

            sb.sleep(5)
            sb.refresh()
            print("⏳ 等待新的过期时间...")
            sb.wait_for_ready_state_complete()
            sb.sleep(3)

            # 提取新的到期日期和倒计时
            try:
                new_page_text = sb.get_page_text() + "\n" + sb.get_page_source()
            except Exception:
                new_page_text = sb.get_page_source()
            new_expiry = get_expiry_from_dom(sb) or extract_expiry_date(new_page_text)
            new_match = re.search(r"(?:Renewal cooldown|Renew in)\s+(\d{1,2}:\d{2}:\d{2})", new_page_text)
            if new_match:
                new_countdown = new_match.group(1)
                print(f"✅ 续期成功！新的倒计时: {new_countdown}")
                if new_expiry:
                    print(f"📅 新的到期日期: {new_expiry}")
                send_telegram_message(
                    format_notification(
                        "✅ 续期成功",
                        extra=f"⏱️ 可续期时间: {format_countdown(new_countdown)}后",
                        expiry_date=new_expiry or "（未获取到）"
                    )
                )
            else:
                if new_expiry and new_expiry != current_expiry:
                    print(f"✅ 续期成功，到期日期已更新为: {new_expiry}")
                    send_telegram_message(
                        format_notification(
                            "✅ 续期成功",
                            extra="到期日期已更新",
                            expiry_date=new_expiry
                        )
                    )
                else:
                    print("⚠️ 续期结果未知，到期日期未变化，请手动检查")
                    send_telegram_message(
                        format_notification(
                            "⚠️ 续期可能未成功",
                            extra="请登录后台检查",
                            expiry_date=current_expiry or "（未获取到）"
                        )
                    )

        else:
            if countdown_text:
                friendly = format_countdown(countdown_text)
                print(f"⏳ 未到续期时间，倒计时: {countdown_text} ({friendly})")
                send_telegram_message(
                    format_notification(
                        "⏳ 未到续期时间",
                        extra=f"⏱️ 可续期时间: {friendly}后",
                        expiry_date=current_expiry or "（未获取到）"
                    )
                )
            else:
                print("ℹ️ 未找到续期按钮或倒计时，状态未知")
                send_telegram_message(
                    format_notification(
                        "ℹ️ 无需续期",
                        extra="当前状态未知，请手动检查",
                        expiry_date=current_expiry or "（未获取到）"
                    )
                )

        print("🏁 脚本执行完毕")

if __name__ == "__main__":
    main()
