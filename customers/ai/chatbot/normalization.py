"""Vietnamese accent-insensitive, conservative teencode and money parsing."""
import re
import unicodedata
from decimal import Decimal
ALIASES={'ko':'khong','kh':'khong','hong':'khong','k':'khong','gid':'gi','nhiu':'bao nhieu','bn':'bao nhieu','ng':'nguoi','t':'toi','tui':'toi','hs':'hai san','dc':'duoc','j':'gi','hem':'khong'}
def normalize(text):
    value=unicodedata.normalize('NFD',str(text).lower().replace('đ','d'))
    value=''.join(c for c in value if unicodedata.category(c)!='Mn')
    value=re.sub(r'(\d)\s+(k|tr)\b',r'\1\2',value)
    value=re.sub(r'\b[a-z]+\b',lambda m:ALIASES.get(m[0],m[0]),value)
    return re.sub(r'\s+',' ',value).strip()
MAX_BUDGET = 999_999_999_999
MONEY_PROMPT = 'Bạn muốn chi tối đa bao nhiêu? Ví dụ: 100.000 đồng, 100k hoặc 1,5 triệu.'
MONEY_INVALID = 'Số tiền chưa hợp lệ. Hãy nhập số tiền lớn hơn 0, ví dụ 100.000 đồng hoặc 1,5 triệu.'


def amount(raw, unit=None):
    value = re.sub(r'\s+', '', normalize(raw))
    mixed = re.fullmatch(r'(\d{1,12})tr(\d{1,3})', value)
    if mixed:
        total = int(mixed[1]) * 1_000_000 + int(mixed[2]) * 10 ** (6 - len(mixed[2]))
        return total if 0 < total <= MAX_BUDGET else None
    match = re.fullmatch(r'([0-9.,]{1,20})(trieu|tr|k|nghin|ngan|vnd|vnđ|dong|d|₫)?', value)
    if not match:
        return None
    number, suffix = match.groups()
    scale = {'tr': 1_000_000, 'trieu': 1_000_000, 'k': 1_000, 'nghin': 1_000, 'ngan': 1_000}.get(suffix or unit, 1)
    if re.fullmatch(r'\d{1,3}(?:\.\d{3})+|\d{1,3}(?:,\d{3})+', number):
        number = re.sub(r'[.,]', '', number)
    elif not re.fullmatch(r'\d+(?:[.,]\d+)?' if scale > 1 else r'\d+', number):
        return None
    total = Decimal(number.replace(',', '.')) * scale
    return int(total) if 0 < total <= MAX_BUDGET and total == total.to_integral_value() else None


def budget_reply(text):
    value = normalize(text).strip(' !?')
    return amount(re.sub(r'^(?:(?:doi|tang|giam)\s+)?(?:ngan sach|toi da|khong qua)\s*[:=]?\s*(?:(?:la|len|xuong|con|thanh)\s+)?', '', value))


def budget_attempt(text):
    return bool(re.search(r'\bngan sach\b|^(?:[+-]?\d|[+-][.,]\d)', normalize(text)))


def price_entities(text):
    value = re.sub(r'\b\d{1,3}(?:[.,]\d{3})+\b', lambda match: re.sub(r'[.,]', '', match[0]), normalize(text))
    money=r'\d+(?:[.,]\d+)?\s*(?:tr\d{1,3}|trieu|tr|k|nghin|ngan|dong|vnd|d|₫)?(?![\w.,])'; result={}
    interval=re.search(r'(?:tu|khoang)\s*('+money+r')\s*(?:den|toi|[-–])\s*('+money+r')',value)
    if interval:
        suffix=re.search(r'(trieu|tr|k|nghin|ngan)\s*$',interval[2]); result={'min_price':amount(interval[1],suffix[1] if suffix else None),'max_price':amount(interval[2])}
    else:
        for key,pattern in [('max_price',r'(?:duoi|toi da|khong qua|tam|ngan sach)\s*('+money+r')'),('min_price',r'(?:tren|it nhat|tu)\s*('+money+r')')]:
            found=re.search(pattern,value)
            if found: result[key]=amount(found[1])
    return {key:value for key,value in result.items() if value is not None}
