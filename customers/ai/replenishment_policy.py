"""Proposed replenishment cadence. Confirm suppliers and storage conditions before use."""
from decimal import Decimal, ROUND_CEILING


# These are purchasing groups for the current local catalogue, not shelf-life limits.
GROUPS = (
    ('Thịt và trứng', 1, 2, 1, 'Chim câu|Lòng đỏ trứng muối|Sườn bò|Sườn cừu|Thịt bò|Thịt gà|Trứng|Ức vịt'),
    ('Hải sản', 1, 2, 1, 'Bào ngư|Bạch tuộc|Cua|Cua tuyết|Cá chẽm|Cá hồi|Cá mú|Cá ngừ|Cá tuyết|Hàu|Hải sâm|Mắt cá ngừ|Sò điệp|Thịt cua|Trứng cá|Tu hài|Tôm|Tôm càng xanh|Tôm hùm|Vi cá|Ốc hương'),
    ('Rau củ và trái cây', 1, 2, 1, 'Cam|Chanh|Chanh dây|Cà chua|Cà chua bi|Cà rốt|Cải thìa|Dưa leo|Gừng|Hành lá|Hương thảo|Khoai tây|Lá húng quế|Lá thyme|Măng tây|Ngò rí|Nấm|Rau mầm|Tiêu xanh|Tỏi|Xà lách|Đậu Hà Lan'),
    ('Sữa và nguyên liệu lạnh', 2, 4, 2, 'Bơ|Kem tươi|Mascarpone|Nước dùng|Phô mai|Sữa'),
    ('Gia vị và sốt', 3, 14, 3, 'Bột paprika|Dầu hào|Dầu ăn|Dầu ô liu|Dấm balsamic|Dấm táo|Gừng ngâm|Lá oregano|Miso|Muối|Mè rang|Mật ong|Nước tương|Sốt XO|Tiêu đen|Tương ớt|Wasabi|Đường'),
    ('Thực phẩm khô', 3, 14, 3, 'Bánh ladyfinger|Bột bắp|Bột cacao|Bột mì|Gelatin|Gạo|Gạo nếp|Hạt sen|Hạt điều|Kỷ tử|Mì|Sô-cô-la|Táo đỏ|Đậu phộng rang'),
    ('Đồ uống và rượu nấu ăn', 3, 7, 3, 'Cà phê|Vang đỏ nấu ăn'),
)
BY_NAME = {
    name.casefold(): (group, lead, cycle, safety)
    for group, lead, cycle, safety, names in GROUPS
    for name in names.split('|')
}


def cycle_proposal(ingredient, *, average, available, configured_policy):
    group, assumed_lead, cycle, safety = BY_NAME.get(ingredient.name.casefold(), (None, None, None, None))
    lead = configured_policy.lead_time_days if configured_policy else assumed_lead
    safety = configured_policy.safety_days if configured_policy else safety
    proposal = {'group': group, 'lead_days': lead, 'cycle_days': cycle, 'safety_days': safety,
                'minimum': None, 'reorder': None, 'target': None, 'excess': None, 'action': ''}
    if cycle is None or average is None or not ingredient.is_active:
        return proposal

    precision = Decimal(1) if ingredient.unit in ('piece', 'portion') else Decimal('.001')
    def units(value):
        return value.quantize(precision, rounding=ROUND_CEILING)

    reserve = max(ingredient.minimum_stock, units(average * safety))
    reorder = units(average * lead + reserve)
    target = units(average * (lead + cycle) + reserve)
    excess = max(Decimal(0), available - target)
    if excess:
        action = 'Tạm dừng hoặc giảm nhập, kiểm tra hạn dùng thực tế trước khi quyết định.'
    elif available <= reorder and target > available:
        action = 'Kiểm tra lịch giao hàng và xác nhận số lượng cần đặt.'
    else:
        action = 'Theo dõi tồn khả dụng đến kỳ rà soát tiếp theo.'
    return {**proposal, 'minimum': reserve, 'reorder': reorder, 'target': target, 'excess': excess, 'action': action}
