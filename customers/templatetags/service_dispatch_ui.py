from django import template

from customers.service_dispatch import booking_assignee, enabled

register = template.Library()


@register.simple_tag(takes_context=True)
def dispatch_booking(context, booking):
    request = context.get('request')
    if not enabled() or not request or request.user.pk != booking.user_id or booking.status != 'CONFIRMED':
        return None
    employee = booking_assignee(booking)
    return {
        'name': employee.full_name if employee else '',
        'official': bool(getattr(booking, 'service_order', None)),
    }
