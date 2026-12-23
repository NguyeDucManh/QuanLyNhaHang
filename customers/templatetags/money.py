from django import template
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from customers.menu_service import format_vnd
from django.utils import timezone
register = template.Library()


@register.filter
def money(value):
    return format_vnd(value)


@register.filter
def vi_integer(value):
    try:
        number = Decimal(str(value)).quantize(Decimal('1'), rounding=ROUND_HALF_UP)
        return f'{int(number):,}'.replace(',', '.')
    except (ValueError, TypeError, InvalidOperation):
        return '—'


@register.filter
def vi_elapsed(value):
    if not value:
        return ''
    minutes = max(0, int((timezone.now() - value).total_seconds()) // 60)
    days, remainder = divmod(minutes, 1440)
    hours, minutes = divmod(remainder, 60)
    if days:
        return f'{days} ngày {hours} giờ'
    if hours:
        return f'{hours} giờ {minutes} phút'
    return f'{minutes} phút'


@register.filter
def vi_quantity(value):
    try:
        number = Decimal(str(value))
        if number.is_finite():
            whole, _, fraction = format(number, ',f').partition('.')
            fraction = fraction.rstrip('0')
            return whole.replace(',', '.') + (',' + fraction if fraction else '')
    except (ValueError, TypeError, InvalidOperation):
        pass
    return 'Lỗi dữ liệu'


@register.filter
def vi_forecast_quantity(value):
    if value is None:
        return '—'
    number = Decimal(str(value))
    if 0 < number < Decimal('.05'):
        return 'Dưới 0,1'
    return vi_quantity(number.quantize(Decimal('.1'), rounding=ROUND_HALF_UP))
