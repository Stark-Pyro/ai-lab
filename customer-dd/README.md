# 客户背调工具（公开信息版）

给一个目标客户的官网地址，自动汇总公开信息生成背调报告。

## 用法

手头有什么输什么，自动识别：

```bash
python3 dd.py https://example.com        # 官网地址
python3 dd.py "Example Fireworks Inc"    # 只有公司名（自动搜官网并深查）
python3 dd.py sales@example.com          # 只有邮箱（查域名/MX 并深查官网）
python3 dd.py +49-30-12345678            # 只有电话（识别国家 + 反查线索）
python3 dd.py "Example Inc" --out report.md
```

零依赖，只用 Python 3 标准库。

## 报告包含

- 域名注册信息（RDAP 公开接口）：注册日期、年龄、注册商、到期日
- 官网公开的邮箱、电话、社媒账号链接
- 首页及 About / Contact / Products 等页面清单与首页摘录
- 风险信号提示：域名太新、无公开邮箱、无社媒、未启用 HTTPS 等
- 人工核实清单（注册信息、口碑搜索、付款安全等）

## 边界

只抓公开信息：不碰海关提单、个人隐私数据，不绕登录和反爬。
报告是线索汇总，不等于结论，关键判断仍需人工核实。

## 后续可加

- Firecrawl 接入（处理 JS 渲染站点）
- OpenCorporates API 查公司注册与董事
- 新闻/口碑搜索汇总
- 批量模式：CSV 输入多家公司，输出对照表
