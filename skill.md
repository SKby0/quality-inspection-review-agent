---
name: brand-entry-review
description: 审核、品牌审核、资料审核、入驻审核、升星审核 — 品牌入驻与升星资料审核工作流。用于电商运营审核品牌文件夹中的商标、授权、质检报告、生产资质、黑名单及五星资料；使用 Umi-OCR 提取扫描件文字，使用 zxing-cpp + OpenCV 多策略解码 QR 码（原始图→灰度→CLAHE→二值化→旋转），并通过浏览器核验质检报告二维码、在线报告或检测机构官网，输出可追溯的审核结论和补件通知。
---

# 品牌入驻资料审核

面向电商运营的品牌入驻、升星和已在品牌库品牌复审。先核已有材料，再补外部核验；不得因 OCR 结果或二维码解析失败而自行臆测通过。

## 审核原则

- 将原始文件、提取结果、网页核验结果分别留存；结论必须能定位到文件页码、字段或网页地址。
- 文字 OCR 使用 **Umi-OCR（RapidOCR/Paddle 推理版）** 处理扫描 PDF 和图片。不要运行本地 `PaddleOCR`、不要把 PaddleOCR/Tesseract 作为扫描件回退方案；它们在运营电脑上的 Python、torch 或 DLL 环境不稳定，容易导致 PDF 扫描失败。
- **QR 码/条形码解码** 使用 `qr_scanner.py`（zxing-cpp + OpenCV 多策略），不要依赖 Umi-OCR 做 QR 解码（Umi-OCR 是文字 OCR 引擎，无法解码二维码）。
- OCR 只用于提取和定位，不能代替人工看章、签名、CMA/CNAS 标识和疑似篡改痕迹。
- 爱企查截图、二维码或在线报告缺失时，先完成能够完成的文件内审查；将外部核验列为"待补/待品牌方确认"，不得仅因材料缺失编造字段或直接判定真实性。
- 发现伪造、在线报告与 PDF 关键字段不一致、商标无效或黑名单命中时，直接驳回；网页暂时不可用、二维码损坏等可补情形，退回补件或联系品牌方，不把它写成"报告造假"。

## 审核路径与材料清单

从文件夹名识别 `{品牌名}-{平台名}-{审核类型}`：

| 情形 | 入驻申请书/货盘表 | 五星评估 |
|---|---|---|
| `-入驻` | 正常审核 | 有货盘链接时核验 |
| `-升星` | 正常审核，申请书须含店铺截图 | 必做 |
| 含"已在品牌库" | 申请书、货盘表可豁免；其他材料照常审核 | 入驻免评；升星仍必做 |

基础材料：质检报告、商标证、一级授权书、入驻申请书、货盘表；第三方生产时还须核生产授权链及适用品类许可证。缺少文件统一按"不通过"处理，除非上述规则明确豁免。

## 0. 建立审核底稿并提取文件

1. 运行 `review_manifest.py` 建立统一清单；它不会改动原始文件。
2. 文字型 PDF 先用 `extract_pdf_text.py`；只要文本层为空、乱码、页数异常或关键字段缺失，即按扫描件用 Umi-OCR 重做。
3. 扫描 PDF、照片、盖章页一律用 Umi-OCR 提取文字。CMA/CNAS 页建议以 300 DPI 渲染后人工复核。
4. **QR 码/条形码** 用 `qr_scanner.py` 单独扫描（zxing-cpp + OpenCV 多策略），不要用 Umi-OCR 做 QR 解码。PDF 先渲染为图片再扫描；图片直接扫描。建议 DPI 250 以上。
5. 对每份提取结果执行 `extract_fields.py --type auto`；必要时分别使用 `trademark`、`authorization`、`quality_report` 等类型。
6. 用 `link_extractor.py` 从 QR 结果 + OCR 文本 + PDF 超链接聚合所有 URL，标准化、SSRF 验证并去重。
7. OCR 不能读出时，保留渲染图并标记"人工目检"，不要改用 PaddleOCR。

```powershell
python {skill_dir}/scripts/review_manifest.py "{审核文件夹}"
python {skill_dir}/scripts/extract_pdf_text.py "{文字型PDF}"
python {skill_dir}/scripts/umi_ocr_client.py "{扫描PDF或图片}" --dpi 300
python {skill_dir}/scripts/umi_ocr_client.py "{审核文件夹}" --batch --dpi 300

# QR 码扫描 — 质检报告优先扫描前 3 页
python {skill_dir}/scripts/qr_scanner.py "{质检报告PDF}" --pdf --dpi 250 --evidence "{审核文件夹}/evidence/"
python {skill_dir}/scripts/qr_scanner.py "{审核文件夹}" --batch --evidence "{审核文件夹}/evidence/"

# 链接聚合 — 从 QR 结果 + OCR 文本 + PDF 超链接提取所有 URL
python {skill_dir}/scripts/link_extractor.py --qr-json "{qr_result}.json" --ocr-file "{ocr_extracted}.json" --pdf "{PDF文件}" -o "{审核文件夹}/links.json"

python {skill_dir}/scripts/extract_fields.py "{提取结果}.json" --type auto
```

如果 Umi-OCR 服务未启动或请求失败：暂停 OCR 步骤，提示运营启动已安装的 Umi-OCR 后重试；仍失败时以 PDF 渲染图人工阅读关键页，并在报告中写明"Umi-OCR 不可用，已人工复核"。

## 1. 商标与爱企查基准核验

先从现有商标证、授权书、申请书和质检报告中提取：商标注册号、商标名称、注册人/申请人、类别、有效期、地址及统一社会信用代码（如有），并先完成内部一致性检查。

再检查是否有爱企查商标查询截图（推荐命名 `爱企查数据.png`）和企业信息截图（可选）。爱企查截图应至少能看见申请人、注册号、类别、商标状态和申请人地址。

| 情况 | 操作 | 结论状态 |
|---|---|---|
| 已提供可读截图 | 用 Umi-OCR 提取并与商标证、申请书、授权书交叉比对 | 正常核验 |
| 未提供截图，但现有文件可核 | 先完成其余审核；通知运营/品牌方登录爱企查补查同一主体并补截图 | 待补外部核验 |
| 未提供截图，且商标证也缺失或无法读出 | 无法核实商标真实性 | 驳回/补件 |
| 爱企查与文件的注册号、申请人、类别、状态不一致 | 写明差异字段和来源 | 驳回 |

商标状态为无效、撤销、异议等失效状态，直接驳回。申请人地址用于境内/境外模板判断；港澳台按境外处理。不要把"未提供爱企查截图"本身写成造假。

## 2. 文件合规与一致性

- 申请书、授权书与对应模板逐字核对固定条款、页面结构、盖章/签章位置；固定内容被删改即驳回。
- 申请人、商标注册号、商品类别跨商标证、申请书、授权书必须一致；授权截止日须为当年 12 月 31 日。
- 第三方生产时，授权链必须覆盖"生产/包装/制造/加工"，且生产方具备对应许可证；仅"销售/经销/推广"不构成生产授权。
- 境外品牌须核实"商标注册人 → 境内转授权公司 → 入驻方"的完整链路；上游文件必须明确可转授权/再授权。
- 根据商品实际属性匹配 3C、工业品生产许可、化妆品、消毒、食品相关等法定资质；以官方要求为准，不以后台勾选代替法规。
- 升星时，核实申请书中的三张店铺截图、粉丝/关注数、TOP3 销量或评价及三款产品差异性。

可用脚本完成文件级初筛，但必须人工复核异常项：

```powershell
python {skill_dir}/scripts/validate_documents.py "{审核文件夹}"
```

国铁商城特有材料要求、提交口径和产品资质判断，读取 [references/guotie-mall-entry.md](references/guotie-mall-entry.md)；其内容与平台最新规则冲突或无法确认时，标记"待运营确认"，不要自行扩展要求。

## 3. 质检报告真实性与在线核验（必须执行）

对每一份质检报告建立"PDF 字段 ↔ 在线原始报告"比对记录。重点防范把 PDF 中的检测标准、结论或二维码替换/拼贴后伪造的情形。

### 3.1 先做 PDF 内审

1. 用 `qr_scanner.py` 扫描质检报告的所有 QR 码/条形码，输出 `qr_result.json`。即使肉眼可见的二维码，也须用 zxing-cpp 多策略解码得到实际 URL，不能凭外观判断。
2. 用 `link_extractor.py` 将 QR 结果、OCR 文本中的印刷 URL、PDF 超链接聚合为统一链接清单 `links.json`。
3. 用 `quality_report_audit.py` 提取并人工查看报告编号、检测机构、产品名称/型号、委托单位、生产单位、检测日期、检测依据/标准、检验结论、CMA/CNAS 标识。
4. 检查 PDF 是否有二维码或可点击/明文网址；记录二维码所在页和网址所在页。
5. **3C 国家强制性认证证书除外**：不要求按本节检查质检报告二维码；仍需按 3C 证书核验要求检查证书编号、持证人、产品型号和有效性。
6. CMA、CNAS 常为艺术字、图形或印章。OCR 未识别到不等于没有：必须放大原页人工目检。CMA 艺术字难识别的情况下，OCR 识别到"MA"也可视为 CMA 标识存在。看不清时写"标识无法清晰辨认，需品牌方提供清晰原件"，不能因为 OCR 漏字直接判无标识。
7. **检测标准适用性校验**：质检报告中的检测依据/标准号必须为 GB/QB 国标/行标，且适用于被检产品品类。从质检报告、申请书、货盘表中提取产品名称/品类，按以下规则判定：
   - **报告无 GB/QB 标准号**（如仅有企业标准 Q/XXX、团体标准 T/XXX 或无任何标准号）→ 标红，报告不通过，通知品牌方提供带国标/行标的质检报告
   - 标准号为 GB/QB 但与产品品类不匹配 → 驳回，写明不适配原因
   - 无法确定标准是否适用 → 标记"待确认检测标准"，通知品牌方
   
   常见易错情形（发现即驳回/标红）：
   - 报告检测依据为企业标准（Q/XXX）或团体标准（T/XXX），非 GB/QB 国标/行标 → 标红不通过
   - 移动硬盘/便携硬盘/外置硬盘 使用 GB/T 26225（仅适用U盘/闪存盘）
   - 产品有对应国标但报告仅引用通用安全标准、缺少产品专用标准
   - 引用已废止的标准版本
   - 报告标准号与产品品类是否匹配无法通过 python 硬编码表判断 → 必须执行联网验证（见 8.）

#### 3.1.8 联网验证标准号适用性（WebSearch）

当 `validation_report.json` 中任一报告的 `standard_check.needs_manual_review == true` 时，**必须**使用 Claude Code 的 WebSearch/WebFetch 工具联网查询应适用的标准号：

**Step 1 — 搜索**: 对每个 `needs_manual_review` 的报告：
- 用 `WebSearch` 搜索 `standard_check.search_query`（如 `"智能电饭煲" GB标准 国家标准`）
- 如产品可能适用轻工行业标准（日化、家纺等），同时搜索 `standard_check.search_query_qb`

**Step 2 — 提取标准号**: 从搜索结果中提取产品应适用的 GB/QB 标准号：
- 优先采纳：**国家标准全文公开系统** (openstd.samr.gov.cn) 或 **全国标准信息公共服务平台** (std.samr.gov.cn) 的结果
- 其次参考：**百度百科** 对应产品词条中的"执行标准"或"国家标准"字段
- 如果首次搜索结果不明确，追加搜索：`「{纯产品名}」 国家标准 检测依据`
- 对强制性认证产品（食品接触、电器安全等），追加搜索：`「{产品名}」 GB 强制性标准`

**Step 3 — 比对**: 将搜索到的应适用标准号与 `standard_check.found`（质检报告中实际引用的标准号）比对：
- **搜索到应适用标准号 且 在 found 中** → 标准适用 ✅，记录搜索来源
- **搜索到应适用标准号 但 不在 found 中** → 驳回 ❌，写明："应适用 `{搜索到的标准号}`，报告实际引用 `{found}`"，附搜索来源 URL
- **搜索无明确结果** → 标记"待人工确认检测标准"，附已尝试的搜索词

**Step 4 — 记录**: 在审核结论中注明：
- 搜索词、搜索来源 URL
- 搜索到的应适用标准号
- 比对结论（匹配/不匹配/不确定）

```powershell
python {skill_dir}/scripts/qr_scanner.py "{质检报告PDF}" --pdf --dpi 250 --evidence "{审核文件夹}/evidence/" -o "{审核文件夹}/qr_result.json"
python {skill_dir}/scripts/link_extractor.py --qr-json "{审核文件夹}/qr_result.json" --ocr-file "{ocr提取}.json" --pdf "{质检报告PDF}" -o "{审核文件夹}/links.json"
python {skill_dir}/scripts/quality_report_audit.py "{质检报告_fields.json}"
```

### 3.2 QR 解码结果分类与处理

`qr_scanner.py` 解码后，先对每个 QR 码的 `raw_value` 进行分类，再决定处理方式：

| QR 解码结果 | 示例 | 含义 | 处理方式 |
|---|---|---|---|
| **报告验证 URL** | `183.6.110.98:8800/ep/...?fileId=xxx` | IP直连或域名的报告验证链接 | ✅ 用浏览器/curl 访问 |
| **HTTPS 报告页** | `https://bg.xxx.com/admin/.../96217` | 检测机构在线报告页 | ✅ 用 Playwright 访问并截图 |
| **纯微信公众号** | `http://weixin.qq.com/r/xxxxx` | 公众号/小程序引流，非报告验证 | ❌ 记录"QR码为微信公众号，无报告验证URL" |
| **检测机构官网首页** | `http://www.wdwonder.com` | 机构官网，非直接验证链接 | ⚠️ 需在官网找到报告查询入口后继续核验 |

**关键判断**：如果一份质检报告的**所有 QR 码都是微信公众号/小程序链接**，则该报告**没有在线验证路径**，状态标记为"无法在线验证"。

### 3.3 在线验证的三种实际场景

对 `links.json` 中的有效 URL，使用 `verify_online_report.mjs`（Playwright）访问。首次使用前在 Skill 根目录执行 `npm install` 和 `npx playwright install chromium`。

#### 场景 A：URL 直接返回 PDF（最常见）

`curl` 返回 `Content-Type: application/pdf` → **直接下载在线原始 PDF**。

```powershell
# 检测 URL 返回类型
curl -I --max-time 15 "{URL}"

# 如果是 PDF，下载后用 PyMuPDF 提取文字
python -c "
import fitz, urllib.request
urllib.request.urlretrieve('{URL}', 'online_report.pdf')
doc = fitz.open('online_report.pdf')
for i in range(len(doc)):
    print(doc[i].get_text())
"
```

下载后：逐页提取在线 PDF 文字，与提交 PDF 的 OCR 文字比对关键字段。比对表格见 3.4。

#### 场景 B：URL 是 Canvas/图片渲染的 SPA 页面

Playwright 访问后 `text` 为空或仅有导航文字（如"在线报告""联系我们"），标题为"报告查看" → **页面是 Canvas 渲染，需对截图做 OCR**。

```powershell
# 1. Playwright 截图（等待 SPA 渲染完成）
node {skill_dir}/scripts/verify_online_report.mjs --url "{URL}" --out "{审核文件夹}/online_verify/online.json"

# 2. 对截图用 Umi-OCR 提取文字
python {skill_dir}/scripts/umi_ocr_client.py "{审核文件夹}/online_verify/online.png"
```

从 OCR 结果中提取：报告编号、委托单位、样品名称、检验标准、检验结论、CMA/CNAS 标识。

#### 场景 C：URL 跳转到不同域名

Playwright 访问后 `final_url` 与原始 URL **域名不同**（如 `fjyktt.com` → `cbtt.yun`）→ 记录域名跳转，标记为"域名跳转异常，需人工确认"。

#### 场景 D：URL 无法访问或需要登录

记录 HTTP 状态码、错误信息和访问时间 → 状态为"待补在线核验"，通知品牌方。

```powershell
node {skill_dir}/scripts/verify_online_report.mjs --url "{URL}" --out "{审核文件夹}/online_verify/{报告编号}_online.json"
```

**通用规则**：不要在公开网站提交不必要的敏感资料，也不要绕过验证码、付费墙或访问限制。遇到验证码或需要账号，记录受限原因并请品牌方提供可公开验证的链接。

### 3.4 在线比对与判定

在线报告可访问时，逐项比对以下字段；任何一项不一致均要保留 PDF 页码、网页地址和网页访问时间：

| 对比字段 | 来源（提交PDF） | 来源（在线报告） | 判定 |
|---|---|---|---|
| 报告编号 | OCR/提取 | 在线PDF/OCR截图 | 不一致＝高度疑似伪造，驳回 |
| 检测机构 | OCR/提取 | 在线PDF/OCR截图 | 不一致＝驳回；域名与机构名称是否匹配也要检查 |
| 产品名称、型号/规格 | OCR/提取 | 在线PDF/OCR截图 | 不一致＝驳回 |
| 委托单位、生产单位 | OCR/提取 | 在线PDF/OCR截图 | 不一致＝驳回 |
| 检测日期 | OCR/提取 | 在线PDF/OCR截图 | 不一致＝驳回 |
| 检验结论 | OCR/提取 | 在线PDF/OCR截图 | 不一致＝驳回 |
| 检测依据/标准 | OCR/提取 | 在线PDF/OCR截图 | PDF 与在线报告不一致＝驳回；例如 PDF 显示 QB，在线原报告为其他标准，按疑似篡改处理 |
| **CMA/CNAS 标识** | 人工目检 | 在线报告 OCR/目检 | **在线报告有 CMA 但提交 PDF 无 CMA**＝疑似篡改，驳回 |
| **域名一致性** | — | Playwright `final_url` | QR 码域名 ≠ 访问后实际域名＝域名跳转异常，标记高风险 |

**CMA/CNAS 交叉验证（关键新增规则）**：

- 在线报告页面或 PDF 中明确显示 CMA 编号/CNAS 标识，但提交的 PDF 中对应位置**没有 CMA/CNAS 标识** → **疑似 PDF 被篡改去除资质标识**，直接驳回
- 这种情况说明品牌方可能将 CMA 标识从 PDF 中删除，以掩盖报告不具备公证效力的缺陷

满足以下条件才可将质检报告标记为"真实性已核验"：

- 在线结果/原始下载件可正常访问，且可追溯至对应检测机构；
- 上表关键字段与 PDF 一致；
- **CMA/CNAS 提交件与在线件一致**（都有或都没有，不能一个有另一个没有）；
- 报告具有适用的 GB/QB 等检测依据，结论为符合/合格；
- 报告仍在公司规定的有效期内。

二维码或网址不能正常访问时，结论只能是"待补在线核验"，并通知品牌方；不得凭报告上印刷的二维码或标准文字判真。发现篡改证据时，在报告中使用"PDF 与在线原始报告字段不一致，疑似篡改"并列出差异，不做无依据的扩展指控。

## 4. 黑名单、有效期与终审

- 运行黑名单初筛，并对命中的机构名称、报告编号和历史驳回记录人工确认；命中确认后直接驳回。
- 检查商标证、质检报告、授权书、应提供的许可证和委托生产协议的有效期；过期即驳回或按公司规则补件。
- 报告中分清三类结论：`通过`、`驳回（可补后重审）`、`驳回（真实性/致命风险）`；"待补在线核验"不得写成通过。

## 5. 审核报告 — 网页版（HTML）

**必须以 HTML 网页形式输出**，名称为 `{品牌名}-{平台名}-审核报告-{yyyy-mm-dd}.html`。文件保存到审核文件夹中。

HTML 报告设计要求：

- **完整、独立、可离线打开**：CSS 内嵌在 `<style>` 中，不依赖外部 CDN
- **专业审核报告风格**：参照检测机构报告排版，使用卡片式布局、色标状态、表格对比
- **响应式设计**：适配 1920px 宽屏和 1366px 笔记本屏幕
- **打印友好**：`@media print` 隐藏按钮，表格不跨页断裂

### HTML 报告结构

```
┌─────────────────────────────────────────────┐
│ 顶部横幅：品牌名 + 平台名 + 审核结论（大色块）│
│ 审核时间 | 境内/境外 | 审核类型              │
├─────────────────────────────────────────────┤
│ 📊 审核结论卡片（通过/驳回/待补，醒目色标）  │
│ 一句话总结                                  │
├─────────────────────────────────────────────┤
│ 📋 文件清单表格                              │
│ 文件名 | 类型 | 页数 | 状态 | 摘要          │
├─────────────────────────────────────────────┤
│ 🔍 质检报告真伪验证（核心模块）              │
│ 每份报告一个卡片：                           │
│  - 提交PDF字段 vs 在线报告字段 对比表        │
│  - QR码解码结果（raw_value + 解码策略）      │
│  - 在线验证方式（PDF下载/网页截图OCR）       │
│  - 域名跳转分析（如有）                      │
│  - CMA/CNAS 交叉验证结果                     │
│  - 判定：✅通过 / ⚠️高风险 / ❌驳回          │
│  - 在线报告截图引用（base64嵌入或相对路径）  │
├─────────────────────────────────────────────┤
│ 🔗 跨文件一致性                              │
│ 📜 授权合规                                  │
│ ⚠️ 风险汇总（色标：🟢🟡🟠🔴）              │
│ 📝 待处理事项清单                            │
└─────────────────────────────────────────────┘
```

### 色标系统

| 颜色 | 含义 | 使用场景 |
|------|------|---------|
| 🟢 绿色 `#27ae60` | 通过/一致 | 字段比对一致、不在黑名单、CMA/CNAS正常 |
| 🟡 黄色 `#f39c12` | 注意/待补 | 待补材料、域名跳转、人工确认项 |
| 🟠 橙色 `#e67e22` | 高风险 | 无CMA/CNAS、字段轻微不一致、域名异常 |
| 🔴 红色 `#e74c3c` | 驳回/致命 | 黑名单命中、关键字段不一致、疑似篡改 |

### 质检报告验证结果表（每份报告一张）

| 验证维度 | 结果 | 详情 |
|----------|------|------|
| QR码解码 | ✅/❌ | 解码值、解码策略（zxing_original/clahe/binary/rot90） |
| 在线访问 | ✅/❌ | HTTP状态、final_url、域名是否一致 |
| 报告编号 | ✅/❌ | 提交值 vs 在线值 |
| 检测机构 | ✅/❌ | 提交值 vs 在线值 + 黑名单检查 |
| 产品名称 | ✅/❌ | 提交值 vs 在线值 |
| 委托单位 | ✅/❌ | 提交值 vs 在线值 |
| 检验标准 | ✅/❌ | 提交值 vs 在线值 |
| 检验结论 | ✅/❌ | 提交值 vs 在线值 |
| CMA/CNAS | ✅/❌ | 提交件 vs 在线件交叉验证 |
| **判定** | — | 通过/高风险/驳回 + 理由 |

### 报告生成后

- 在浏览器中打开 HTML 文件确认排版正常
- 截图关键区域留存（审核结论卡片 + 质检对比表）
- 不要生成 Markdown 版本代替 HTML 版本；HTML 是唯一交付格式

### 沟通模板

缺爱企查截图通知：

> 请基于商标注册号及申请人查询爱企查，并补充可读的商标查询截图（须展示申请人、注册号、类别、状态、地址）。当前已完成文件内审，外部商标核验待补。

质检在线核验异常通知（无法访问）：

> 质检报告 {编号} 的二维码/网址在 {访问时间} 无法正常验证（{实际情况}）。请提供可公开访问的报告查询链接、检测机构查询路径或可下载的在线原始报告。

质检在线核验异常通知（字段不一致）：

> 质检报告 {编号} 的在线验证发现以下字段不一致：{列出差异字段及提交值 vs 在线值}。请提供检测机构说明及原始报告。如在线报告字段与 PDF 不一致且无合理解释，将按疑似篡改处理。

质检在线核验异常通知（CMA/CNAS 缺失）：

> 质检报告 {编号} 在线验证页面显示该报告具有 CMA/CNAS 资质标识，但您提交的 PDF 中缺少对应标识。请在 {截止日} 前提供带有完整 CMA/CNAS 标识的原始报告。

质检报告无非GB/QB国标行标通知：

> 质检报告 {编号} 的检测依据为 {标准号}，非 GB/QB 国家/行业标准，不符合平台要求。请提供具有 CMA/CNAS 资质且检测依据为 GB/QB 国标或行业标准的质检报告。

质检标准适用性异常通知：

> 质检报告 {编号} 的检测标准 {标准号} 不适用于被检产品「{产品名称}」（{品类}）。{不适配说明}。请提供使用适用标准检测的报告。

## 脚本与规则库

| 资源 | 用途 |
|---|---|
| `scripts/review_manifest.py` | 统一枚举、分类文件和缺件/待核验提示 |
| `scripts/umi_ocr_client.py` | 扫描件文字 OCR（Umi-OCR HTTP 客户端） |
| `scripts/qr_scanner.py` | **QR 码/条形码多策略解码**（zxing-cpp + OpenCV：原始图→灰度→CLAHE→二值化→旋转） |
| `scripts/link_extractor.py` | **URL 聚合**（QR 结果 + OCR 印刷 URL + PDF 超链接），标准化、SSRF 验证、去重 |
| `scripts/extract_fields.py` | 提取标准化字段 |
| `scripts/quality_report_audit.py` | 质检报告离线字段、网址及在线比对结果 |
| `scripts/verify_online_report.mjs` | Playwright 访问记录、页面文字和截图 |
| `scripts/assemble_review_evidence.py` | 汇总清单、质检审计与在线证据为统一索引 |
| `scripts/validate_documents.py` | 完整性、日期、黑名单、基础质检初筛 |
| `references/guotie-mall-entry.md` | 国铁商城入驻资料口径和待确认项 |
| `references/quality-report-verification.md` | 质检报告核验字段、结论和异常话术 |

### 审核完成后的清理

**必须执行**：审核报告生成完毕后，清理审核过程中产生的**所有**中间文件，**只保留原始提交材料和 HTML 审核报告**。运营人员不会手动清理，Skill 必须自动完成。

**清理清单**：

| 删除 | 文件/目录 | 说明 |
|------|----------|------|
| ✅ 删除 | `review_manifest.json` | 审核底稿，HTML报告中已包含全部信息 |
| ✅ 删除 | `[OCR]_*.txt`, `[OCR]_*.jsonl`, `*_umi_ocr.json` | OCR中间结果 |
| ✅ 删除 | `*_fields.json`, `*_extracted.json`, `[规范化]_*.json` | 字段提取中间JSON |
| ✅ 删除 | `qr_result.json`, `*_qr.json` | QR扫描中间JSON |
| ✅ 删除 | `links.json` | 链接提取中间JSON |
| ✅ 删除 | `online-report.json`, `*_online.json` | 在线验证中间JSON |
| ✅ 删除 | `tmp_*/`, `*_page_*.png` | PDF渲染临时图片 |
| ✅ 删除 | `online_verify/` **整个目录** | 在线验证截图和下载的PDF（报告中已引用关键信息） |
| ✅ 删除 | `evidence/` **整个目录** | QR码裁剪证据（报告中已记录解码值） |
| ✅ 删除 | `审核报告.md`, `审核报告_v2.md` | 旧版Markdown报告 |

**保留清单**（仅这两类）：

| 保留 | 说明 |
|------|------|
| ❌ 保留 | 原始提交材料 — 商标证、授权书、质检报告、申请书、货盘表、许可证等原始 PDF/图片 |
| ❌ 保留 | HTML 审核报告 — `{品牌名}-{平台名}-审核报告-{yyyy-mm-dd}.html` |

**清理命令**（审核完成后立即执行）：

```powershell
# 进入审核文件夹
$dir = "{审核文件夹}"
Set-Location $dir

# 删除所有中间文件
Remove-Item -Force "review_manifest.json" -ErrorAction SilentlyContinue
Remove-Item -Force "[OCR]_*" -ErrorAction SilentlyContinue
Remove-Item -Force "[规范化]_*" -ErrorAction SilentlyContinue
Remove-Item -Force "*_fields.json" -ErrorAction SilentlyContinue
Remove-Item -Force "*_extracted.json" -ErrorAction SilentlyContinue
Remove-Item -Force "*_umi_ocr.json" -ErrorAction SilentlyContinue
Remove-Item -Force "qr_result.json" -ErrorAction SilentlyContinue
Remove-Item -Force "links.json" -ErrorAction SilentlyContinue
Remove-Item -Force "online-report.json" -ErrorAction SilentlyContinue
Remove-Item -Force "*_online.json" -ErrorAction SilentlyContinue
Remove-Item -Recurse -Force "tmp_*" -ErrorAction SilentlyContinue
Remove-Item -Recurse -Force "online_verify" -ErrorAction SilentlyContinue
Remove-Item -Recurse -Force "evidence" -ErrorAction SilentlyContinue
Remove-Item -Force "审核报告.md" -ErrorAction SilentlyContinue
Remove-Item -Force "审核报告_v2.md" -ErrorAction SilentlyContinue

# 确认清理结果
Write-Output "=== 清理完成，保留文件 ==="
Get-ChildItem -Name
```

**清理后文件夹应该只剩下原始文件 + 一个 HTML 报告**，例如：
```
片仔癀-logo.jpg
片仔癀-商标注册证-24786057.pdf
片仔癀-商标注册证-29720843.pdf
片仔癀-授权书.pdf
片仔癀-化妆品生产许可证.pdf
片仔癀-商标使用证明+委托生产协议.pdf
劳保用品-个人防护-个人卫生-片仔癀-2025-11-21-质检报告.pdf
片仔癀-欧菲斯-审核报告-2026-07-22.html
```
