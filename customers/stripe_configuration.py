"""Shared, secret-free readiness checks for hosted Stripe Test Checkout."""
from urllib.parse import urlparse
from django.conf import settings


def valid_return_origin(origin):
    try:
        base = urlparse(origin)
        port = base.port
        return (base.scheme in ('http', 'https') and bool(base.hostname)
                and (port is None or port > 0)
                and base.username is None and base.password is None
                and not base.query and not base.fragment and base.path in ('', '/'))
    except ValueError:
        return False


def configuration_errors(*, return_origin=None):
    errors=[]
    key=settings.STRIPE_SECRET_KEY.strip()
    secret=settings.STRIPE_WEBHOOK_SECRET.strip()
    if not key:
        errors.append('Thiếu STRIPE_SECRET_KEY trong môi trường chạy Django.')
    elif not key.startswith(('sk_test_','rk_test_')):
        errors.append('STRIPE_SECRET_KEY phải là key Test Mode, không dùng live key.')
    if not secret:
        errors.append('Thiếu STRIPE_WEBHOOK_SECRET của Stripe CLI hoặc webhook Test Mode.')
    elif not secret.startswith('whsec_'):
        errors.append('STRIPE_WEBHOOK_SECRET không đúng định dạng whsec_.')
    if not valid_return_origin(return_origin or settings.STRIPE_PUBLIC_BASE_URL):
        errors.append('STRIPE_PUBLIC_BASE_URL phải là origin hợp lệ, ví dụ http://127.0.0.1:8000.')
    # Hosted Checkout redirects to Stripe; a publishable key is not required.
    return errors


def payment_readiness(booking, deposit, now, *, return_origin=None):
    """Explain the first blocker without changing deposit/booking state."""
    if deposit.reconciliation_required:
        return 'RECONCILIATION', 'Giao dịch cần nhà hàng đối soát; chưa thể thanh toán lại.'
    if deposit.status=='SUCCEEDED':
        return 'PAID', 'Tiền cọc đã được ghi nhận.'
    if deposit.expires_at<=now or deposit.status=='EXPIRED':
        return 'EXPIRED', 'Đã hết thời gian giữ bàn. Vui lòng tạo đặt bàn mới.'
    if booking.status!='PENDING_DEPOSIT' or deposit.status not in ('PENDING','FAILED'):
        return 'NOT_PAYABLE', 'Trạng thái đặt bàn hiện tại không cho phép thanh toán tiền cọc.'
    if configuration_errors(return_origin=return_origin):
        return 'CONFIGURATION', 'Nhà hàng chưa cấu hình đầy đủ Stripe Test Mode; vui lòng liên hệ quản lý.'
    return 'READY', 'Có thể mở Stripe Checkout trong thời gian giữ bàn.'

