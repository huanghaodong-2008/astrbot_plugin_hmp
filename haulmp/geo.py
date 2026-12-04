"""游戏坐标 <-> 经纬度、最近城市、朝向罗盘。"""
from __future__ import annotations

import math

R = 6370997.0
D2R = math.pi / 180.0

LAT1 = 37 * D2R
LAT2 = 65 * D2R
LAT0 = 50 * D2R
LON0 = 15 * D2R
N = math.log(math.cos(LAT1) / math.cos(LAT2)) / math.log(
    math.tan(math.pi / 4 + LAT2 / 2) / math.tan(math.pi / 4 + LAT1 / 2)
)
F = (math.cos(LAT1) * math.pow(math.tan(math.pi / 4 + LAT1 / 2), N)) / N
RHO0 = (R * F) / math.pow(math.tan(math.pi / 4 + LAT0 / 2), N)
SM = (R * math.pi) / 180

COMPASS = ["北", "东北", "东", "东南", "南", "西南", "西", "西北"]
COMPASS_EN = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]


def game_to_lnglat(x: float, z: float) -> tuple[float, float]:
    i = math.floor(x / 4000)
    r = math.floor(z / 4000)
    a = x - 16660
    s = z - 4150
    if i <= -8 and r <= -2 and not (i == -8 and r == -2):
        a = (a - 15550) * 0.75
        s = (s - 2750) * 0.75
    px = a * 0.0001729241463 * SM
    py = s * -0.000171570875 * SM
    rho = math.sqrt(px * px + (RHO0 - py) * (RHO0 - py))
    theta = math.atan2(px, RHO0 - py)
    lon = LON0 + theta / N
    lat = 2 * math.atan(math.pow((R * F) / rho, 1 / N)) - math.pi / 2
    return lon / D2R, lat / D2R


def haversine(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    p1 = lat1 * D2R
    p2 = lat2 * D2R
    dp = (lat2 - lat1) * D2R
    dl = (lon2 - lon1) * D2R
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(max(0.0, a)))


def merc_y(lat: float) -> float:
    return math.log(math.tan(math.pi / 4 + (lat * math.pi) / 360))


def heading_bearing(p: dict) -> tuple[float | None, str]:
    """返回 (角度 0=北, 中文方位)。"""
    h = p.get("h")
    x, z = p.get("x"), p.get("z")
    if h is None or x is None or z is None:
        return None, "—"
    try:
        lon_a, lat_a = game_to_lnglat(x, z)
        lon_b, lat_b = game_to_lnglat(x - math.sin(h), z - math.cos(h))
        deg = math.degrees(
            math.atan2(((lon_b - lon_a) * math.pi) / 180, merc_y(lat_b) - merc_y(lat_a))
        )
        deg = (deg + 360) % 360
        idx = int((deg + 22.5) // 45) % 8
        return deg, COMPASS[idx]
    except Exception:  # noqa: BLE001
        return None, "—"


def load_cities(places_json: dict) -> list[tuple[str, float, float]]:
    out = []
    for p in (places_json.get("places") or []):
        if not p or p.get("category") != "city":
            continue
        c = p.get("coordinates")
        if isinstance(c, str):
            parts = c.split()
            if len(parts) < 2:
                continue
            lon, lat = float(parts[0]), float(parts[1])
        elif isinstance(c, (list, tuple)) and len(c) >= 2:
            lon, lat = float(c[0]), float(c[1])
        else:
            continue
        out.append((str(p.get("name") or ""), lon, lat))
    return out


def nearest_city(cities: list[tuple[str, float, float]], lon: float, lat: float) -> tuple[str, float]:
    best = ("未知区域", 9e9)
    for name, clon, clat in cities:
        d = haversine(lon, lat, clon, clat)
        if d < best[1]:
            best = (name, d)
    return best


KNOWN_CITY_ZH: dict[str, str] = {
    "Aberdeen": "阿伯丁", "Amsterdam": "阿姆斯特丹", "Antwerp": "安特卫普", "Berlin": "柏林",
    "Bern": "伯尔尼", "Birmingham": "伯明翰", "Bratislava": "布拉迪斯拉发", "Bremen": "不来梅",
    "Brno": "布尔诺", "Brussels": "布鲁塞尔", "Calais": "加来", "Cambridge": "剑桥",
    "Cardiff": "加的夫", "Carlisle": "卡莱尔", "Dover": "多佛", "Dresden": "德累斯顿",
    "Duisburg": "杜伊斯堡", "Düsseldorf": "杜塞尔多夫", "Edinburgh": "爱丁堡", "Erfurt": "爱尔福特",
    "Felixstowe": "费利克斯托", "Frankfurt": "法兰克福", "Glasgow": "格拉斯哥", "Grimsby": "格里姆斯比",
    "Hamburg": "汉堡", "Hannover": "汉诺威", "Helsinki": "赫尔辛基", "Hull": "赫尔",
    "Ivalo": "伊瓦洛", "Kassel": "卡塞尔", "Kiel": "基尔", "Köln": "科隆", "Leipzig": "莱比锡",
    "Liège": "列日", "Lille": "里尔", "London": "伦敦", "Luxembourg": "卢森堡", "Lyon": "里昂",
    "Mannheim": "曼海姆", "Manchester": "曼彻斯特", "Marseille": "马赛", "Milano": "米兰",
    "München": "慕尼黑", "Napoli": "那不勒斯", "Newcastle": "纽卡斯尔", "Nürnberg": "纽伦堡",
    "Oslo": "奥斯陆", "Paris": "巴黎", "Pescara": "佩斯卡拉", "Plymouth": "普利茅斯",
    "Praha": "布拉格", "Roma": "罗马", "Rostock": "罗斯托克", "Rotterdam": "鹿特丹",
    "Sheffield": "谢菲尔德", "Southampton": "南安普顿", "Stockholm": "斯德哥尔摩",
    "Stuttgart": "斯图加特", "Swansea": "斯旺西", "Tallinn": "塔林", "Tampere": "坦佩雷",
    "Torino": "都灵", "Turku": "图尔库", "Umeå": "于默奥", "Verona": "维罗纳", "Warszawa": "华沙",
    "Wien": "维也纳", "Wrocław": "弗罗茨瓦夫", "Zürich": "苏黎世", "Bergen": "卑尔根",
    "Kristiansand": "克里斯蒂安桑", "Stavanger": "斯塔万格", "Trondheim": "特隆赫姆",
    "Ålesund": "奥勒松", "Molde": "莫尔德", "Kristiansund": "克里斯蒂安松", "Narvik": "纳尔维克",
    "Tromsø": "特罗姆瑟", "Bodo": "博德", "Bodø": "博德", "Osnabrück": "奥斯纳布吕克",
    "Bremerhaven": "不来梅哈芬", "Gedser": "盖瑟", "Göteborg": "哥德堡", "Malmö": "马尔默",
    "Odense": "欧登塞", "København": "哥本哈根", "Aarhus": "奥胡斯", "Esbjerg": "埃斯比约",
    "Groningen": "格罗宁根", "Enschede": "恩斯赫德", "Eindhoven": "埃因霍温", "Utrecht": "乌得勒支",
    "Genova": "热那亚", "Firenze": "佛罗伦萨", "Bari": "巴里", "Bologna": "博洛尼亚",
    "Palermo": "巴勒莫", "Catania": "卡塔尼亚", "Cagliari": "卡利亚里", "Sassari": "萨萨里",
    "Montpellier": "蒙彼利埃", "Toulouse": "图卢兹", "Bordeaux": "波尔多", "Nantes": "南特",
    "Rennes": "雷恩", "Le Mans": "勒芒", "Reims": "兰斯", "Metz": "梅斯", "Strasbourg": "斯特拉斯堡",
    "Dijon": "第戎", "Clermont-Ferrand": "克莱蒙费朗", "Limoges": "利摩日", "Orléans": "奥尔良",
    "Rouen": "鲁昂", "Le Havre": "勒阿弗尔", "Caen": "卡昂", "Brest": "布雷斯特",
    "La Rochelle": "拉罗谢尔", "Bayonne": "巴约讷", "Pau": "波城", "Perpignan": "佩皮尼昂",
    "Nice": "尼斯", "Ajaccio": "阿雅克肖", "Bastia": "巴斯蒂亚", "Porto-Vecchio": "韦基奥港",
    "Venezia": "威尼斯", "Trieste": "的里雅斯特", "Verona ": "维罗纳", "Parma": "帕尔马",
    "Modena": "摩德纳", "Livorno": "里窝那", "Ancona": "安科纳", "Taranto": "塔兰托",
    "Villa San Giovanni": "圣乔瓦尼镇", "Messina": "墨西拿", "Siracusa": "锡拉库萨",
    "Graz": "格拉茨", "Linz": "林茨", "Salzburg": "萨尔茨堡", "Innsbruck": "因斯布鲁克",
    "Klagenfurt": "克拉根福", "Villach": "菲拉赫", "Wels": "韦尔斯", "St. Pölten": "圣珀尔滕",
    "Brno ": "布尔诺", "Ostrava": "俄斯特拉发", "Plzeň": "比尔森", "Hradec Králové": "赫拉德茨-克拉洛韦",
    "Szczecin": "什切青", "Gdańsk": "格但斯克", "Bydgoszcz": "比得哥什", "Łódź": "罗兹",
    "Kraków": "克拉科夫", "Katowice": "卡托维兹", "Lublin": "卢布林", "Białystok": "比亚韦斯托克",
    "Rzeszów": "热舒夫", "Kielce": "凯尔采", "Quedlinburg": "奎德林堡", "Magdeburg": "马格德堡",
    "Erfurt ": "爱尔福特", "Jena": "耶拿", "Würzburg": "维尔茨堡", "Bayreuth": "拜罗伊特",
    "Regensburg": "雷根斯堡", "Passau": "帕绍", "Ulm": "乌尔姆", "Augsburg": "奥格斯堡",
    "Rosenheim": "罗森海姆", "Garmisch-Partenkirchen": "加米施-帕滕基兴", "Freiburg": "弗赖堡",
    "Basel": "巴塞尔", "Zürich ": "苏黎世", "Luzern": "卢塞恩", "St. Gallen": "圣加仑",
    "Chur": "库尔", "Sion": "锡永", "Lugano": "卢加诺", "Genève": "日内瓦", "Bern ": "伯尔尼",
    "Dover ": "多佛", "Portsmouth": "朴茨茅斯", "Folkestone": "福克斯通", "Brighton": "布莱顿",
    "Oxford": "牛津", "Nottingham": "诺丁汉", "Leicester": "莱斯特", "Coventry": "考文垂",
    "Liverpool": "利物浦", "Leeds": "利兹", "York": "约克", "Middlesbrough": "米德尔斯堡",
    "Sunderland": "桑德兰", "Peterborough": "彼得伯勒", "Norwich": "诺里奇", "Ipswich": "伊普斯威奇",
    "Reading": "雷丁", "Exeter": "埃克塞特", "Bristol": "布里斯托尔", "Cardiff ": "加的夫",
    "Inverness": "因弗内斯", "Perth": "珀斯", "Stirling": "斯特灵", "Ayr": "艾尔",
    "Stranraer": "斯特兰拉尔", "Larne": "拉恩", "Belfast": "贝尔法斯特", "Dublin": "都柏林",
    "Wexford": "韦克斯福德", "Cork": "科克", "Galway": "戈尔韦", "Sligo": "斯莱戈",
    "Donegal": "多尼戈尔", "Letterkenny": "莱特肯尼",
}


def city_zh(name: str) -> str:
    return KNOWN_CITY_ZH.get(name, name)
