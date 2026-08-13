"""测试 _parse_jd_screenshots 多品类兼容性"""
import sys
sys.path.insert(0, ".")
from validate_documents import _parse_jd_screenshots


# ====== 测试用例 ======

# 1. JD 食品类（原场景，确保不退化）
jd_food = """
京东
哈尔滨红肠 110g*10支
￥39.90
累计评价50万+
正宗哈尔滨儿童肠 50g*5支  ￥19.90  累计评价30万+
京式蒜香肠 200g  ￥25.00  累计评价15万+
粉丝 120万 关注
"""

# 2. JD 电子品类
jd_electronics = """
JD自营
无线蓝牙耳机 降噪版
￥199
累计评价10万+
京东
智能手表 运动版 ￥299 累计评价8万+
关注 50万
"""

# 3. 天猫 化妆品
tmall_cosmetics = """
天猫国际
保湿精华液 30ml
￥189
月销量5万+
修复面霜 50g ￥259 月销量3万+
粉丝 80万
"""

# 4. 天猫 服装
tmall_clothing = """
淘宝网
纯棉短袖T恤 白色
￥59
月销量20万+
冰丝阔腿裤 黑色 ￥89 已售12万
粉丝 200万 关注
"""

# 5. JD 饮料
jd_beverage = """
京东自营
纯牛奶 250ml*24盒 ￥69.90 累计评价100万+
有机豆奶 1L*6瓶 ￥49.90 累计评价40万+
粉丝 150万
"""

# 6. 无 ￥ 符号（退化场景）
no_price = """
京东
哈尔滨红肠 110g 累计评价50万+
粉丝 30万
"""

# 7. 多SKU去重（同一产品不同规格）
sku_dedup = """
京东
火腿肠 50g*10支 ￥19.90 累计评价50万+
火腿肠 100g*5支 ￥29.90 累计评价30万+
火腿肠 200g*3支 ￥39.90 累计评价15万+
粉丝 100万
"""

# 8. Tmall 无万单位
tmall_raw = """
天猫
螺蛳粉 300g*3包 ￥29.90 月销量5000+
粉丝 20万
"""

# 9. 天猫超市
tmall_super = """
天猫超市
有机大米 5kg ￥49.90 月销量50万+
金龙鱼食用油 1.8L ￥39.90 月销量30万+
粉丝 60万
"""


def test(name, text):
    print(f"\n{'='*60}")
    print(f"测试: {name}")
    r = _parse_jd_screenshots(text)
    print(f"  平台: {r['platform']}, 粉丝: {r['fans_count']}, "
          f"TOP3合计: {r['top3_total']}, "
          f"differentiated: {r.get('products_differentiated')}")
    for i, p in enumerate(r['top3_products']):
        print(f"    [{i+1}] {p['name'][:50]} | {p['count']}")
    return r


# 运行全部
test("JD 食品（原场景 — 确保不退化）", jd_food)
test("JD 电子品（蓝牙耳机/智能手表）", jd_electronics)
test("天猫 化妆品（精华液/面霜 ml单位）", tmall_cosmetics)
test("天猫 服装（T恤/裤子 无规格）", tmall_clothing)
test("JD 饮料（牛奶/豆奶 ml/L单位）", jd_beverage)
test("无￥退化场景（规格回退）", no_price)
test("多SKU去重（同一产品变体）", sku_dedup)
test("天猫 无万单位（原始数字）", tmall_raw)
test("天猫超市 食品（kg/L单位）", tmall_super)

print(f"\n{'='*60}")
print("全部测试完成!")
