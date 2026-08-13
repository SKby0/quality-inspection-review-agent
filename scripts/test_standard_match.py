"""测试增强后的 _check_standard_match"""
import sys, json
sys.path.insert(0, ".")
from validate_documents import _check_standard_match

# 测试1: 在映射表中的产品（红茶）
print("=== 测试1: 红茶（在映射表中）===")
r = _check_standard_match("金骏眉红茶 250g", "检验依据：GB/T 13738.1-2017  检验结论：合格")
print(json.dumps(r, ensure_ascii=False, indent=2))

# 测试2: 不在映射表中的产品（电饭煲）
print("\n=== 测试2: 电饭煲（不在映射表中）===")
r = _check_standard_match("智能电饭煲 4L", "检验依据：GB 4706.1-2015 GB 4706.19-2013  检验结论：合格")
print(json.dumps(r, ensure_ascii=False, indent=2))

# 测试3: 不在映射表 + 含QB标准
print("\n=== 测试3: 防晒霜（不在映射表中，含QB标准）===")
r = _check_standard_match("防晒霜 SPF50+ PA+++", "检验依据：QB/T 2286-1997  检验结论：合格")
print(json.dumps(r, ensure_ascii=False, indent=2))

# 测试4: 产品名为空
print("\n=== 测试4: 产品名为空 ===")
r = _check_standard_match("", "检验依据：GB/T 1234.1-2020  检验结论：合格")
print(json.dumps(r, ensure_ascii=False, indent=2))

print("\n全部测试完成!")
