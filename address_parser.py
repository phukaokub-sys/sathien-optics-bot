"""Pull name / phone / postcode / address out of a messy Thai chat message.
It only SUGGESTS - the shop always checks and confirms in the dashboard."""
import re

def valid_phone(digits):
    """Thai numbers: mobiles (06/08/09) have 10 digits, landlines (02-07) have 9."""
    d = re.sub(r"\D", "", digits or "")
    if re.fullmatch(r"0[689]\d{8}", d):
        return True
    return bool(re.fullmatch(r"0[2-7]\d{7}", d))
PREFIX = r"(?:คุณ|นางสาว|น\.ส\.|นส\.|ด\.ช\.|ด\.ญ\.|นาย(?=\s)|นาง(?=\s))"
ADDR_HINT = re.compile(r"\d|หมู่|ม\.|ซอย|ซ\.|ถนน|ถ\.|ตำบล|ต\.|แขวง|อำเภอ|อ\.|เขต|จังหวัด|จ\.|มบ\.|หมู่บ้าน|คอนโด|อาคาร|กรุงเทพ|กทม")
def parse(messages):
    text = "\n".join(messages)
    out = {"name": "", "phone": "", "address": "", "postcode": "", "missing": []}
    # phone: 0xx-xxx-xxxx, spaces, +66
    t2 = text.replace("+66", "0")
    t2 = re.sub(r"(ส่งที่|ที่อยู่|ที่อยู่จัดส่ง)\s*[:：]?\s*", "", t2)
    t2 = re.sub(r"\s*(ชื่อผู้รับ|ชื่อ)\s*[:：]?\s*", "\n", t2)
    t2 = re.sub(r"(เบอร์โทร|เบอร์|โทร\.?|tel)\s*[:：]?", " ", t2, flags=re.I)
    m = re.search(r"0[\s-]?[689](?:[\s-]?\d){8}", t2)
    if m and valid_phone(m.group()):
        out["phone"] = re.sub(r"\D", "", m.group())
        t2 = t2.replace(m.group(), " ")
    pc = re.search(r"(?<!\d)([1-9]\d{4})(?!\d)", t2)
    if pc: out["postcode"] = pc.group(1)
    lines = [l.strip(" ,") for l in re.split(r"[\n]", t2) if l.strip(" ,")]
    name_line = None
    for l in lines:                       # 1) line with a name prefix
        mm = re.match(PREFIX + r"\s*(\S+\s+\S+)", l)
        if mm: name_line = l; out["name"] = mm.group(1); break
    if not name_line:                     # 2) short line with no address words
        for l in lines:
            if not ADDR_HINT.search(l) and ":" not in l and 2 <= len(l.split()) <= 3 and len(l) < 40:
                name_line = l; out["name"] = l; break
    rest = []
    for l in lines:
        if l == name_line:
            l = re.sub(r"^" + PREFIX + r"?\s*" + re.escape(out["name"]), "", l).strip()
        if l: rest.append(l)
    out["address"] = re.sub(r"\s+", " ", " ".join(rest)).strip()
    for k, label in [("name","ชื่อผู้รับ"),("phone","เบอร์โทร"),("postcode","รหัสไปรษณีย์")]:
        if not out[k]: out["missing"].append(label)
    if len(out["address"]) < 15: out["missing"].append("ที่อยู่ (สั้นเกินไป)")
    return out
