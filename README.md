# brand-entry-review 品牌入驻审核 Agent

面向电商运营的**品牌入驻 / 升星 / 在库复审**资料审核工作流。核验商标、一级授权书、质检报告、生产资质、黑名单及五星资料，通过 OCR + 二维码解码 + 在线报告核验，输出可追溯的 **HTML 审核报告**。

> 结论遵循「可追溯」原则：原始文件、提取结果、网页核验结果分别留存，每个判定都能定位到文件页码、字段或网页地址。

## 功能特性

- **扫描件 / 图片 OCR**：调用 Umi-OCR（RapidOCR/Paddle 推理版）提取文字，不依赖本地 PaddleOCR / Tesseract
- **二维码 / 条形码解码**：`zxing-cpp` + `OpenCV` 多策略（原始图 → 灰度 → CLAHE → 二值化 → 旋转）
- **在线报告真实性核验**：Playwright 访问质检报告验证链接，比对「提交 PDF 字段 vs 在线原始报告字段」，识别域名跳转与 CMA/CNAS 篡改
- **检测标准适用性校验**：报告必须引用适用品类的 GB/QB 国标/行标，必要时联网验证
- **黑名单 / 有效期 / 授权链 / 实体一致性**：多校验器自动初筛，异常项人工复核
- **HTML 报告**：卡片式、色标状态、响应式、可离线打开、打印友好

## 目录结构

```
brand-entry-review/
├── skill.md                          # Skill 定义与完整审核流程说明
├── references/
│   ├── guotie-mall-entry.md          # 国铁商城入驻资料口径
│   └── quality-report-verification.md # 质检报告核验字段与话术
├── scripts/
│   ├── brand_review_cli.py           # 命令行审核入口（提取→字段→校验→报告→清理）
│   ├── web_server.py                 # Web 审核平台（任务式）
│   ├── review_manifest.py            # 建立统一文件清单（只读，不改原件）
│   ├── extract_pdf_text.py           # 文字型 PDF 文本提取
│   ├── umi_ocr_client.py             # Umi-OCR HTTP 客户端（扫描件/图片 OCR）
│   ├── scan_ocr.py / ocr_image.py    # 扫描件 / 图片 OCR 与多路增强
│   ├── preprocess_image.py           # OpenCV 图像预处理
│   ├── qr_scanner.py                 # QR/条形码多策略解码
│   ├── link_extractor.py             # URL 聚合（QR + OCR + PDF 超链接，含 SSRF 防护）
│   ├── extract_fields.py             # 标准化字段提取
│   ├── quality_report_audit.py       # 质检报告离线字段 / 网址 / 在线比对
│   ├── assemble_review_evidence.py   # 汇总清单、质检审计、在线证据为统一索引
│   ├── validate_documents.py         # 完整性 / 日期 / 黑名单 / 质检 / 授权链等初筛
│   ├── generate_report.py            # DeepSeek 智能审核报告生成器（JSON 分析 + HTML）
│   └── verify_online_report.mjs      # Playwright 在线报告访问、截图与记录
└── package.json                      # Node 依赖（Playwright）
```

## 环境要求

| 依赖 | 用途 |
|------|------|
| Python 3.x | 大部分脚本 |
| Node.js + npm | `verify_online_report.mjs`（Playwright） |
| Umi-OCR | 扫描件文字 OCR（需运营电脑已安装并启动） |
| DeepSeek API Key | 生成审核报告（`generate_report.py`） |

Python 侧未打包 `requirements.txt`，按脚本 `import` 报错提示补装即可（常见：`pymupdf`、`opencv-python`、`zxing-cpp`、`numpy`）。

## 快速开始

1. 安装 Node 依赖：

   ```bash
   npm install
   npx playwright install chromium
   ```

2. 配置 DeepSeek 密钥（从环境变量读取，**不要写进代码**）：

   ```powershell
   $env:DEEPSEEK_API_KEY = "你的 DeepSeek Key"
   ```

3. 对某个审核文件夹运行审核：

   ```powershell
   python scripts/brand_review_cli.py "C:\path\to\{品牌名}-{平台名}-入驻"
   ```

   完整的分步命令与审核规则，见 [skill.md](skill.md)。

## 配置

| 环境变量 | 必填 | 说明 |
|----------|------|------|
| `DEEPSEEK_API_KEY` | 是 | DeepSeek API 密钥，用于生成审核报告 |

> 密钥只在运行时从环境变量读取，任何脚本都不硬编码密钥。请勿将 `.env` 或含密钥的文件提交到仓库。

## 审核流程概览

1. **建立底稿**：`review_manifest.py` 枚举文件，`extract_pdf_text.py` / `umi_ocr_client.py` 提取文字，`qr_scanner.py` 解码二维码
2. **字段提取**：`extract_fields.py` 提取商标、授权、质检等标准化字段
3. **自动初筛**：`validate_documents.py` 做完整性、日期、黑名单、授权链、质检合规校验
4. **在线核验**：`link_extractor.py` 聚合 URL → `verify_online_report.mjs` 访问在线报告 → 字段比对
5. **生成报告**：`generate_report.py` 输出 `{品牌名}-{平台名}-审核报告-{日期}.html`，并清理中间文件

## 安全与注意事项

- **密钥管理**：DeepSeek Key 只通过 `DEEPSEEK_API_KEY` 环境变量注入，代码中不含任何密钥
- **SSRF 防护**：`link_extractor.py` 会拦截内网地址段
- **不绕过验证码/付费墙**：遇到需要登录或验证码的在线报告，记录受限原因并请品牌方提供可公开验证链接
- **中间文件自动清理**：审核完成后仅保留原始提交材料与 HTML 报告（见 skill.md「审核完成后的清理」）
