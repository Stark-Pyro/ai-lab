#!/usr/bin/env python3
"""客户背调工具（公开信息版）

输入目标客户的官网地址，自动抓取公开信息并生成 Markdown 背调报告：
- 官网首页及 About / Contact / Products 等常见页面
- 公开联系方式（邮箱、电话）、社媒账号链接
- 域名注册信息（RDAP 公开接口）：注册时间、注册商、到期时间
- 风险信号启发式检查（域名年龄、联系方式缺失、无社媒等）

只使用公开信息。不抓取海关提单、个人隐私数据，不绕过登录或反爬限制。

用法：
    python3 dd.py https://example.com
    python3 dd.py https://example.com --name "Example Inc" --out report.md
"""

import argparse
import http.client
import json
import re
import ssl
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
TIMEOUT = 15
COMMON_PATHS = ["/about", "/about-us", "/contact", "/contact-us",
                "/products", "/services", "/company"]
SOCIAL_DOMAINS = ["facebook.com", "instagram.com", "linkedin.com",
                  "youtube.com", "tiktok.com", "twitter.com", "x.com"]
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"(?:\+\d{1,3}[\s.-]?)?(?:\(\d{2,4}\)[\s.-]?)?\d{3,4}[\s.-]\d{3,4}(?:[\s.-]\d{3,4})?")


class TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.links = []
        self.title = ""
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
    text = "\n".join(p.parts)
    return p.title.strip(), text, p.links


def rdap_lookup(domain):
    """RDAP 公开接口查域名注册信息。"""
    data = None
    last_err = ""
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


def domain_age_years(registered):
    try:
        d = datetime.strptime(registered, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - d).days / 365.25
    except Exception:
        return None


def main():
    ap = argparse.ArgumentParser(description="客户背调工具（公开信息版）")
    ap.add_argument("url", help="目标客户官网地址，如 https://example.com")
    ap.add_argument("--name", default="", help="公司名（可选，写进报告标题）")
    ap.add_argument("--out", default="", help="报告输出路径（默认打印到终端）")
    args = ap.parse_args()

    base = args.url if "://" in args.url else "https://" + args.url
    parsed = urllib.parse.urlparse(base)
    domain = parsed.netloc.lower().removeprefix("www.")
    origin = f"{parsed.scheme}://{parsed.netloc}"

    pages = []
    emails, phones, socials = set(), set(), set()
    homepage_title, homepage_text = "", ""

    targets = [base] + [origin + p for p in COMMON_PATHS]
    seen = set()
    for url in targets:
        if url in seen:
            continue
        seen.add(url)
        try:
            final_url, html = fetch(url)
        except Exception:
            continue
        title, text, links = parse_page(html)
        if len(text) < 80:  # 空页面/跳转页跳过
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

    rdap = rdap_lookup(domain)
    age = domain_age_years(rdap.get("registered", "")) if rdap.get("registered") else None

    risks = []
    if age is not None and age < 1:
        risks.append(f"域名注册不足 1 年（{rdap['registered']}），新站信号，核实公司实体")
    if not emails:
        risks.append("官网未公开邮箱，只有表单/私信联系的要多留个心眼")
    if not socials:
        risks.append("官网未挂社媒账号，品牌存在感弱")
    if not pages:
        risks.append("官网抓不到内容（可能全站 JS 渲染或反爬），需人工打开核实")
    if parsed.scheme != "https":
        risks.append("官网未启用 HTTPS，正规公司少见")

    name = args.name or homepage_title or domain
    lines = [f"# 客户背调报告：{name}", "",
             f"- 官网：{base}",
             f"- 域名：{domain}",
             f"- 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}", "",
             "## 域名注册（RDAP 公开数据）"]
    if rdap.get("error"):
        lines.append(f"- 查询失败：{rdap['error']}")
    else:
        lines += [f"- 注册日期：{rdap.get('registered', '未知')}"
                  + (f"（约 {age:.1f} 年）" if age is not None else ""),
                  f"- 到期日期：{rdap.get('expires', '未知')}",
                  f"- 注册商：{rdap.get('registrar', '未知')}",
                  f"- 状态：{rdap.get('status', '未知')}"]
    lines += ["", "## 公开联系方式",
              f"- 邮箱：{', '.join(sorted(emails)) or '未公开'}",
              f"- 电话：{', '.join(sorted(phones)[:5]) or '未公开'}",
              f"- 社媒：{', '.join(sorted(socials)) or '未挂链接'}",
              "", "## 官网页面"]
    lines += [f"- {p['title'] or '(无标题)'} — {p['url']}（正文约 {p['chars']} 字）"
              for p in pages] or ["- 未抓到页面"]
    lines += ["", "## 首页内容摘录",
              (homepage_text[:1500] + "…") if homepage_text else "（无）",
              "", "## 风险信号"]
    lines += [f"- ⚠️ {r}" for r in risks] or ["- 未发现明显风险信号（不等于无风险，仍需人工核实）"]
    lines += ["", "## 人工核实清单",
              "- [ ] 公司注册信息（所在国企业登记 / OpenCorporates）",
              "- [ ] 社媒账号活跃度与粉丝量，帖子是否与主营业务一致",
              "- [ ] 谷歌搜公司名 + review / scam / lawsuit 看口碑",
              "- [ ] 要求对方提供营业执照、税务号、银行账户名是否与公司名一致",
              "- [ ] 首单小额试单 + 安全付款方式（T/T 预付比例谈判）",
              "", "> 本报告只汇总公开信息，结论需人工判断。"]
    report = "\n".join(lines)

    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(report)
        print(f"报告已写入 {args.out}")
    else:
        print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
