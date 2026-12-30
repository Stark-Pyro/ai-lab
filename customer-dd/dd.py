#!/usr/bin/env python3
"""客户背调工具（公开信息版）

手头有什么就输什么，自动识别：
    python3 dd.py https://example.com          # 官网地址
    python3 dd.py "Example Fireworks Inc"      # 只有公司名
    python3 dd.py sales@example.com            # 只有邮箱
    python3 dd.py +1-555-123-4567              # 只有电话
    python3 dd.py "Example Inc" --out report.md

报告包含：域名注册（RDAP）、官网公开联系方式与社媒、邮箱域名
MX 记录与免费邮箱识别、电话国家/地区识别、公司名搜索线索、
风险信号与人工核实清单。只使用公开信息，不碰海关提单与个人隐私。
"""

import argparse
import http.client
import json
import re
import shutil
import subprocess
import ssl
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
TIMEOUT = 15
COMMON_PATHS = ["/about", "/about-us", "/contact", "/contact-us",
                "/products", "/services", "/company"]
SOCIAL_DOMAINS = ["facebook.com", "instagram.com", "linkedin.com",
                  "youtube.com", "tiktok.com", "twitter.com", "x.com"]
DIRECTORY_DOMAINS = ["wikipedia.org", "facebook.com", "instagram.com",
                     "linkedin.com", "youtube.com", "yelp.com", "bbb.org",
                     "dnb.com", "zoominfo.com", "crunchbase.com",
                     "bloomberg.com", "indeed.com", "glassdoor.com",
                     "mapquest.com", "yellowpages.com", "manta.com"]
FREE_MAIL = {"gmail.com", "yahoo.com", "hotmail.com", "outlook.com",
             "icloud.com", "aol.com", "protonmail.com", "gmx.com",
             "mail.com", "yandex.com", "qq.com", "163.com", "126.com"}
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"(?:\+\d{1,3}[\s.-]?)?(?:\(\d{2,4}\)[\s.-]?)?\d{3,4}[\s.-]\d{3,4}(?:[\s.-]\d{3,4})?")
# 常见国家码（节选）
COUNTRY_CODES = {"1": "美国/加拿大", "44": "英国", "49": "德国", "31": "荷兰",
                 "48": "波兰", "39": "意大利", "34": "西班牙", "33": "法国",
                 "60": "马来西亚", "66": "泰国", "62": "印尼", "65": "新加坡",
                 "61": "澳大利亚", "81": "日本", "82": "韩国", "91": "印度",
                 "971": "阿联酋", "966": "沙特", "55": "巴西", "52": "墨西哥",
                 "27": "南非", "234": "尼日利亚", "86": "中国", "852": "香港",
                 "886": "台湾", "90": "土耳其", "7": "俄罗斯/哈萨克斯坦"}


class TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts, self.links, self.title = [], [], ""
        self._in_title = False
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self._skip += 1
        if tag == "title":
            self._in_title = True
        if tag == "a":
            for k, v in attrs:
                if k == "href" and v:
                    self.links.append(v)

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript") and self._skip:
            self._skip -= 1
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._skip:
            return
        text = data.strip()
        if not text:
            return
        if self._in_title:
            self.title += text
        self.parts.append(text)


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=TIMEOUT, context=ctx) as resp:
        try:
            raw = resp.read(2_000_000)
        except http.client.IncompleteRead as e:
            raw = e.partial or b""
        charset = resp.headers.get_content_charset() or "utf-8"
        return resp.geturl(), raw.decode(charset, errors="replace")


def parse_page(html):
    p = TextExtractor()
    try:
        p.feed(html)
    except Exception:
        pass
    return p.title.strip(), "\n".join(p.parts), p.links


def rdap_lookup(domain):
    data, last_err = None, ""
    for url in (f"https://rdap.verisign.com/com/v1/domain/{domain}",
                f"https://rdap.org/domain/{domain}"):
        req = urllib.request.Request(url, headers={"User-Agent": UA,
                                                    "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            break
        except Exception as e:
            last_err = str(e)
    if data is None:
        return {"error": last_err}
    out = {}
    for ev in data.get("events", []):
        if ev.get("eventAction") == "registration":
            out["registered"] = ev.get("eventDate", "")[:10]
        if ev.get("eventAction") == "expiration":
            out["expires"] = ev.get("eventDate", "")[:10]
    for ent in data.get("entities", []):
        if "registrar" in ent.get("roles", []):
            for item in ent.get("vcardArray", [None, []])[1]:
                if item and item[0] == "fn":
                    out["registrar"] = item[3]
    out["status"] = ", ".join(data.get("status", []))
    return out


def mx_lookup(domain):
    url = f"https://dns.google/resolve?name={domain}&type=MX"
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        return [a["data"] for a in data.get("Answer", [])]
    except Exception:
        return []


def search_company(name):
    """公开搜索（Bing 优先，DuckDuckGo 备用），返回 (标题, 链接) 列表。"""
    q = urllib.parse.quote(name)
    results = []
    try:
        _, html = fetch(f"https://www.bing.com/search?q={q}")
        for m in re.finditer(r'<li class="b_algo".*?<h2[^>]*><a[^>]+href="([^"]+)"[^>]*>(.*?)</a>',
                             html, re.S):
            href = m.group(1).replace("&amp;", "&")
            title = re.sub(r"<[^>]+>", "", m.group(2)).strip()
            if href.startswith("http") and "bing.com" not in href:
                results.append((title, href))
    except Exception:
        pass
    if not results and shutil.which("curl"):
        # 部分搜索站对 Python 客户端返回反爬挑战页，curl 可正常取回
        try:
            html = subprocess.run(
                ["curl", "-s", "-m", "20", "-A", UA,
                 f"https://html.duckduckgo.com/html/?q={q}"],
                capture_output=True, text=True).stdout
            for m in re.finditer(r'class="result__a" href="([^"]+)"[^>]*>(.*?)</a>', html):
                href, title = m.group(1), re.sub(r"<[^>]+>", "", m.group(2)).strip()
                if "uddg=" in href:
                    href = urllib.parse.unquote(href.split("uddg=")[1].split("&")[0])
                if href.startswith("http"):
                    results.append((title, href))
        except Exception:
            pass
    if not results:
        try:
            _, html = fetch(f"https://html.duckduckgo.com/html/?q={q}")
            for m in re.finditer(r'class="result__a" href="([^"]+)"[^>]*>(.*?)</a>', html):
                href, title = m.group(1), re.sub(r"<[^>]+>", "", m.group(2)).strip()
                if "uddg=" in href:
                    href = urllib.parse.unquote(href.split("uddg=")[1].split("&")[0])
                if href.startswith("http"):
                    results.append((title, href))
        except Exception:
            pass
    return results[:10]


def guess_official_site(results):
    for _, href in results:
        host = urllib.parse.urlparse(href).netloc.lower().removeprefix("www.")
        if not any(host.endswith(d) for d in DIRECTORY_DOMAINS):
            return f"https://{host}"
    return ""


def analyze_phone(raw):
    digits = re.sub(r"\D", "", raw)
    info = {"raw": raw, "digits": digits, "country": "", "valid": False}
    if raw.strip().startswith("+"):
        for length in (3, 2, 1):
            code = digits[:length]
            if code in COUNTRY_CODES:
                info["country"] = f"+{code} {COUNTRY_CODES[code]}"
                break
    info["valid"] = 7 <= len(digits) <= 15
    return info


def website_dd(base):
    """对官网做背调，返回结构化结果。"""
    parsed = urllib.parse.urlparse(base)
    domain = parsed.netloc.lower().removeprefix("www.")
    origin = f"{parsed.scheme}://{parsed.netloc}"
    pages, emails, phones, socials = [], set(), set(), set()
    homepage_title, homepage_text = "", ""
    for url in dict.fromkeys([base] + [origin + p for p in COMMON_PATHS]):
        try:
            final_url, html = fetch(url)
        except Exception:
            continue
        title, text, links = parse_page(html)
        if len(text) < 80:
            continue
        pages.append({"url": final_url, "title": title, "chars": len(text)})
        if not homepage_title:
            homepage_title, homepage_text = title, text
        emails.update(e.lower() for e in EMAIL_RE.findall(html)
                      if not e.lower().endswith((".png", ".jpg", ".gif")))
        phones.update(p.strip() for p in PHONE_RE.findall(text)
                      if sum(c.isdigit() for c in p) >= 7)
        for link in links:
            host = urllib.parse.urlparse(link).netloc.lower()
            if any(host.endswith(d) for d in SOCIAL_DOMAINS):
                socials.add(link.split("?")[0])
    return {"base": base, "domain": domain, "scheme": parsed.scheme,
            "pages": pages, "emails": emails, "phones": phones,
            "socials": socials, "title": homepage_title,
            "text": homepage_text, "rdap": rdap_lookup(domain)}


def domain_age_years(registered):
    try:
        d = datetime.strptime(registered, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - d).days / 365.25
    except Exception:
        return None


def detect_input(raw):
    s = raw.strip()
    if EMAIL_RE.fullmatch(s):
        return "email"
    digits = re.sub(r"\D", "", s)
    if re.fullmatch(r"\+?[\d\s().-]+", s) and 7 <= len(digits) <= 15:
        return "phone"
    if "://" in s or re.fullmatch(r"[\w-]+(\.[\w-]+)+(/\S*)?", s):
        return "url"
    return "name"


def main():
    ap = argparse.ArgumentParser(description="客户背调工具（公开信息版）")
    ap.add_argument("target", help="官网地址 / 公司名 / 邮箱 / 电话，任选其一")
    ap.add_argument("--name", default="", help="公司名（可选）")
    ap.add_argument("--out", default="", help="报告输出路径（默认打印）")
    args = ap.parse_args()

    kind = detect_input(args.target)
    lines, risks = [], []
    site, search_results = None, []
    title_name = args.name or args.target

    if kind == "email":
        email = args.target.strip().lower()
        domain = email.split("@")[1]
        lines += ["## 邮箱分析", f"- 邮箱：{email}", f"- 域名：{domain}"]
        if domain in FREE_MAIL:
            lines.append("- 类型：免费邮箱（Gmail/Yahoo 等）")
            risks.append("对方用免费邮箱联系，正规公司通常用企业域名邮箱，要求提供企业邮箱和官网")
        else:
            mx = mx_lookup(domain)
            lines.append(f"- 邮件服务器（MX）：{'; '.join(mx) if mx else '未查到'}")
            if not mx:
                risks.append("邮箱域名没有 MX 记录，该邮箱可能收不到信或域名是摆设")
            site = website_dd(f"https://{domain}")
            title_name = args.name or site["title"] or domain
    elif kind == "phone":
        info = analyze_phone(args.target)
        lines += ["## 电话分析", f"- 号码：{info['raw']}",
                  f"- 国家/地区：{info['country'] or '未识别（无国家码）'}",
                  f"- 位数：{len(info['digits'])}（{'正常' if info['valid'] else '异常'}）"]
        if not info["valid"]:
            risks.append("电话位数异常，核对号码是否真实")
        q = urllib.parse.quote(f'"{args.target.strip()}"')
        lines += [f"- 反查线索：https://www.google.com/search?q={q}",
                  f"- 反查线索：https://duckduckgo.com/?q={q}"]
        risks.append("只有电话时信息有限，务必向对方要公司全名、官网和企业邮箱再深查")
    elif kind == "name":
        search_results = search_company(args.target)
        lines += ["## 公司名搜索线索"]
        lines += [f"- [{t}]({h})" for t, h in search_results] or ["- 未搜到结果"]
        official = guess_official_site(search_results)
        if official:
            lines.append(f"- 推测官网：{official}（已自动深查，结果见下；请人工确认是不是同一家）")
            site = website_dd(official)
        else:
            risks.append("搜不到疑似官网，这家公司网络存在感很弱或名称太泛，加城市/国家再搜")
    else:  # url
        base = args.target if "://" in args.target else "https://" + args.target
        site = website_dd(base)
        title_name = args.name or site["title"] or site["domain"]

    if site:
        rdap = site["rdap"]
        age = domain_age_years(rdap.get("registered", "")) if rdap.get("registered") else None
        lines += ["", "## 域名注册（RDAP 公开数据）", f"- 域名：{site['domain']}"]
        if rdap.get("error"):
            lines.append(f"- 查询失败：{rdap['error']}")
        else:
            lines += [f"- 注册日期：{rdap.get('registered', '未知')}"
                      + (f"（约 {age:.1f} 年）" if age is not None else ""),
                      f"- 到期日期：{rdap.get('expires', '未知')}",
                      f"- 注册商：{rdap.get('registrar', '未知')}"]
            if age is not None and age < 1:
                risks.append(f"域名注册不足 1 年（{rdap['registered']}），新站信号，核实公司实体")
        lines += ["", "## 公开联系方式",
                  f"- 邮箱：{', '.join(sorted(site['emails'])) or '未公开'}",
                  f"- 电话：{', '.join(sorted(site['phones'])[:5]) or '未公开'}",
                  f"- 社媒：{', '.join(sorted(site['socials'])) or '未挂链接'}",
                  "", "## 官网页面"]
        lines += [f"- {p['title'] or '(无标题)'} — {p['url']}（正文约 {p['chars']} 字）"
                  for p in site["pages"]] or ["- 未抓到页面"]
        lines += ["", "## 首页内容摘录",
                  (site["text"][:1500] + "…") if site["text"] else "（无）"]
        if not site["emails"]:
            risks.append("官网未公开邮箱，只有表单/私信联系的要多留个心眼")
        if not site["socials"]:
            risks.append("官网未挂社媒账号，品牌存在感弱")
        if not site["pages"]:
            risks.append("官网抓不到内容（可能全站 JS 渲染或反爬），需人工打开核实")
        if site["scheme"] != "https":
            risks.append("官网未启用 HTTPS，正规公司少见")

    report_lines = [f"# 客户背调报告：{title_name}", "",
                    f"- 输入：{args.target}（识别为："
                    + {"url": "官网", "name": "公司名", "email": "邮箱",
                       "phone": "电话"}[kind] + "）",
                    f"- 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}", ""]
    report_lines += lines
    report_lines += ["", "## 风险信号"]
    report_lines += [f"- ⚠️ {r}" for r in risks] or \
        ["- 未发现明显风险信号（不等于无风险，仍需人工核实）"]
    report_lines += ["", "## 人工核实清单",
                     "- [ ] 公司注册信息（所在国企业登记 / OpenCorporates）",
                     "- [ ] 社媒账号活跃度与粉丝量，帖子是否与主营业务一致",
                     "- [ ] 谷歌搜公司名 + review / scam / lawsuit 看口碑",
                     "- [ ] 要求对方提供营业执照、税务号，银行账户名与公司名是否一致",
                     "- [ ] 首单小额试单 + 安全付款方式（T/T 预付比例谈判）",
                     "", "> 本报告只汇总公开信息，结论需人工判断。"]
    report = "\n".join(report_lines)

    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(report)
        print(f"报告已写入 {args.out}")
    else:
        print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
