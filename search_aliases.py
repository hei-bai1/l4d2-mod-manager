"""Local Chinese term expansion for Steam Workshop search."""

from __future__ import annotations

import re


# Curated bilingual L4D2 vocabulary. All matching is case-insensitive only for
# Latin aliases; Chinese keys are literal phrases. Longer keys are consumed first.
CHINESE_SEARCH_ALIASES: dict[str, list[str]] = {
    "人物模型": ["player models", "character models", "survivor", "model"],
    "手电筒": ["flashlight", "torch"], "手电": ["flashlight", "torch"],
    "消防斧": ["fireaxe", "fire axe", "fire_axe"], "消防斧头": ["fireaxe", "fire axe", "fire_axe"],
    "斧头": ["axe", "hatchet"], "撬棍": ["crowbar"], "武士刀": ["katana"], "太刀": ["katana"], "砍刀": ["machete"],
    "平底锅": ["frying pan", "pan"], "电吉他": ["guitar"], "吉他": ["guitar"], "铲子": ["shovel"], "铁铲": ["shovel"],
    "棒球棒": ["baseball bat", "bat"], "板球棒": ["cricket bat"], "高尔夫球杆": ["golf club"], "警棍": ["tonfa", "nightstick"], "草叉": ["pitchfork"],
    "近战": ["melee"], "近战武器": ["melee", "melee weapons"], "武器": ["weapon", "weapons"], "枪械": ["weapon", "firearm"],
    "步枪": ["rifle"], "狙击枪": ["sniper", "sniper rifle"], "霰弹枪": ["shotgun"], "冲锋枪": ["smg"], "手枪": ["pistol"],
    "榴弹发射器": ["grenade launcher"], "投掷物": ["throwable"], "弹药": ["ammo"], "装弹": ["reload"], "无限弹药": ["infinite ammo", "unlimited ammo"],
    "后坐力": ["recoil"], "伤害": ["damage"], "射速": ["fire rate"], "换弹": ["reload"], "枪声": ["gun sound", "weapon sound"],
    "幸存者": ["survivors", "survivor"], "角色": ["survivor", "character"], "特感": ["special infected"], "特殊感染者": ["special infected"],
    "感染者": ["infected"], "丧尸": ["infected", "zombie"], "僵尸": ["infected", "zombie"],
    "女巫": ["witch"], "坦克": ["tank"], "猎手": ["hunter"], "烟鬼": ["smoker"], "胖子": ["boomer"], "口水妹": ["spitter"], "骑师": ["jockey"], "冲锋者": ["charger"],
    "教练": ["coach"], "埃利斯": ["ellis"], "尼克": ["nick"], "罗谢尔": ["rochelle"], "佐伊": ["zoey"], "路易斯": ["louis"], "比尔": ["bill"], "弗朗西斯": ["francis"],
    "初音未来": ["hatsune miku", "miku"], "初音": ["hatsune miku", "miku"],
    "地图": ["campaign", "map"], "战役": ["campaign"], "模式": ["mutation", "mode"], "突变": ["mutation"], "对抗": ["versus"], "生存": ["survival"], "清道夫": ["scavenge"],
    "界面": ["hud", "ui"], "字体": ["font"], "准星": ["crosshair"], "菜单": ["menu"], "图标": ["icon"], "加载画面": ["loading screen"],
    "音效": ["sound", "sfx"], "声音": ["sound"], "音乐": ["music"], "语音": ["voice"], "背景音乐": ["music"],
    "模型": ["model", "models"], "材质": ["texture", "material"], "贴图": ["texture", "skin"], "皮肤": ["skin", "texture"],
    "特效": ["effect", "particle"], "粒子": ["particle"], "光照": ["lighting", "light"], "亮度": ["brightness", "brighter"], "更亮": ["brighter", "bright"],
    "夜视": ["night vision"], "高亮": ["glow", "highlight"], "修复": ["fix"], "优化": ["performance", "optimization"], "增强": ["enhance", "better"],
    "禁止": ["disable", "no"], "移除": ["remove", "no"], "替换": ["replace", "replacement"], "全替换": ["full replacement", "replace all"],
    "速度": ["speed"], "跳跃": ["jump"], "爬梯": ["ladder"], "梯子": ["ladder"], "血量": ["health"], "生命值": ["health"],
    "手雷": ["grenade", "pipe bomb"], "燃烧瓶": ["molotov"], "药丸": ["pills"], "医疗包": ["medkit"], "电击器": ["defibrillator"],
    "暴走": ["rage", "frenzy"], "自动": ["auto"], "无限": ["infinite", "unlimited"], "更大的": ["bigger"], "更好": ["better"],
}
_CJK = re.compile(r"[\u3400-\u9fff]")


def has_cjk(text: str) -> bool:
    return bool(_CJK.search(str(text or "")))


def expand_chinese_query(query: str, translator=None) -> dict:
    """Expand Chinese terms into Steam-compatible OR search text.

    translator (optional) is called only for meaningful Chinese words left
    after local glossary matches; failures are ignored and never block search.
    """
    original = re.sub(r"\s+", " ", str(query or "")).strip()
    if not original or not has_cjk(original):
        return {"search_text": original, "query_expanded": False, "alias_hits": [], "expanded_terms": [], "translated_query": "", "unmatched_chinese": ""}
    remaining = original
    hits: list[str] = []
    aliases: list[str] = []
    for term in sorted(CHINESE_SEARCH_ALIASES, key=len, reverse=True):
        if term in remaining:
            remaining = remaining.replace(term, " ")
            hits.append(term)
            aliases.extend(CHINESE_SEARCH_ALIASES[term])
    residual = re.sub(r"[\s，。,.!?？！/\\、:：;；()（）\[\]【】]+", "", remaining)
    translated = ""
    if _CJK.search(residual) and translator:
        try:
            candidate = re.sub(r"\s+", " ", str(translator(original) or "")).strip()
            if candidate and candidate.casefold() != original.casefold() and re.search(r"[A-Za-z]", candidate):
                translated = candidate[:180]
        except Exception:
            translated = ""
    terms: list[str] = []
    seen = set()
    for item in [original, *aliases, translated]:
        clean = re.sub(r"\s+", " ", str(item or "")).strip()
        if clean and clean.casefold() not in seen:
            seen.add(clean.casefold())
            terms.append(clean)
    expanded = " OR ".join(terms)[:650]
    return {"search_text": expanded, "query_expanded": len(terms) > 1, "alias_hits": hits,
            "expanded_terms": terms, "translated_query": translated, "unmatched_chinese": residual}
