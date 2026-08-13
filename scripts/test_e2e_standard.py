"""端到端测试：质检报告标准校验 → 联网验证标志"""
import sys, json, os, tempfile
sys.path.insert(0, ".")
from validate_documents import check_quality_report, _check_standard_match

# 模拟创建一个审核文件夹
with tempfile.TemporaryDirectory() as tmpdir:
    # 创建一个 mock _extracted.json，包含两份质检报告
    mock = {
        "质检报告_绿茶检测.pdf_fields.json": {
            "has_url": {"value": "https://example.com/report/123"},
            "testing_institution": {"value": "国家茶叶质量监督检验中心"},
            "testing_standard": {"value": "GB/T 14456.1-2016"},
            "product_name": {"value": "龙井绿茶 250g"},
            "test_result": {"value": "符合"},
            "ocr_text": "CMA CAL 国家茶叶质量监督检验中心\n检验依据：GB/T 14456.1-2016\n产品名称：龙井绿茶 250g\n检验结论：符合",
            "all_text": "CMA CAL 国家茶叶质量监督检验中心\n检验依据：GB/T 14456.1-2016\n产品名称：龙井绿茶 250g\n检验结论：符合",
        },
        "质检报告_电饭煲检测.pdf_fields.json": {
            "has_url": {"value": "https://example.com/report/456"},
            "testing_institution": {"value": "中国家用电器检测所"},
            "testing_standard": {"value": "GB 4706.1-2015 GB 4706.19-2013"},
            "product_name": {"value": "智能电饭煲 4L"},
            "test_result": {"value": "合格"},
            "ocr_text": "CMA CNAS 中国家用电器检测所\n检验依据：GB 4706.1-2015 GB 4706.19-2013\n产品名称：智能电饭煲 4L\n检验结论：合格",
            "all_text": "CMA CNAS 中国家用电器检测所\n检验依据：GB 4706.1-2015 GB 4706.19-2013\n产品名称：智能电饭煲 4L\n检验结论：合格",
        },
    }
    for fname, data in mock.items():
        with open(os.path.join(tmpdir, fname), 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)

    # 执行质检报告校验
    result = check_quality_report(tmpdir)

    print(f"总报告数: {result['total_reports']}")
    print(f"通过数: {result['passed_reports']}")
    print(f"整体通过: {result['passed']}\n")

    for report in result['reports']:
        sc = report['standard_check']
        print(f"--- {report['file']} ---")
        print(f"  产品: {report['product']}")
        print(f"  品类: {sc['category']}")
        print(f"  匹配: {sc['matched']}")
        print(f"  发现标准: {sc['found']}")
        print(f"  期望标准: {sc['expected']}")
        print(f"  需联网验证: {sc.get('needs_manual_review', False)}")
        if sc.get('needs_manual_review'):
            print(f"  搜索词(GB): {sc.get('search_query')}")
            print(f"  搜索词(QB): {sc.get('search_query_qb')}")
            print(f"  搜索提示: {sc.get('search_hint', '')[:80]}...")
        print()

    # 验证关键断言
    reports = result['reports']
    tea = [r for r in reports if '绿茶' in r['file']][0]
    cooker = [r for r in reports if '电饭煲' in r['file']][0]

    assert tea['standard_check']['matched'] == True, "绿茶应匹配成功"
    assert tea['standard_check']['category'] == '绿茶', "绿茶应被识别为绿茶品类"
    assert cooker['standard_check']['matched'] is None, "电饭煲不应在预设规则中"
    assert cooker['standard_check']['needs_manual_review'] == True, "电饭煲应标记为需联网验证"
    assert '智能电饭煲' in cooker['standard_check']['search_query'], "搜索词应包含产品名"
    assert 'GB标准' in cooker['standard_check']['search_query'], "搜索词应包含GB标准"
    assert 'SPF50' not in cooker['standard_check']['search_query'], "搜索词不应包含规格"

    print("✅ 全部断言通过!")
