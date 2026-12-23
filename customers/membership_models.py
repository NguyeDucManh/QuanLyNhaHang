"""Additive membership policy/snapshots. Existing invoices and points stay intact."""
from decimal import Decimal, InvalidOperation
import re
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models


def default_tiers():
    return [{'tier': tier, 'minimum': minimum, 'percent': rate, 'benefits': ''}
        for tier, minimum, rate in [('MEMBER', '0', '3'), ('SILVER', '2000000', '5'),
            ('GOLD', '5000000', '7'), ('VIP', '15000000', '12')]]


class MembershipPolicy(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    tiers = models.JSONField(default=default_tiers)
    revision = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        default_permissions = ()
        permissions = [('manage_membership_policy', 'Quản lý chính sách thành viên')]
        constraints = [models.CheckConstraint(condition=models.Q(pk=1), name='membership_policy_singleton')]

    def clean(self):
        super().clean()
        try:
            if not isinstance(self.tiers, list) or not 1 <= len(self.tiers) <= 20:
                raise ValueError
            codes = [row['tier'] for row in self.tiers]
            if len(set(codes)) != len(codes) or any(not re.fullmatch(r'[A-Z][A-Z0-9_]{0,11}', code) for code in codes):
                raise ValueError
            minimums = [Decimal(str(row['minimum'])) for row in self.tiers]
            rates = [Decimal(str(row['percent'])) for row in self.tiers]
            earn_rates = [Decimal(str(row.get('points_multiplier', '1'))) for row in self.tiers]
            if any(not x.is_finite() for x in minimums+rates+earn_rates) or minimums[0] != 0 or not self.tiers[0].get('active',True):
                raise ValueError
            if any(not 0 <= rate <= 10 for rate in earn_rates):
                raise ValueError
            if any(a >= b for a, b in zip(minimums, minimums[1:])) or any(x>Decimal('999999999999.99') for x in minimums) or any(not 0 <= x <= 100 for x in rates):
                raise ValueError
            if any(len(str(row.get('benefits', ''))) > 2000 or len(str(row.get('name', ''))) > 60
                   or not isinstance(row.get('active', True), bool) for row in self.tiers):
                raise ValueError
        except (KeyError, TypeError, ValueError, InvalidOperation):
            raise ValidationError('Mã hạng phải duy nhất. Xếp hạng theo ngưỡng tăng dần từ 0; hạng cơ sở phải hoạt động. Ưu đãi từ 0 đến 100%.')


class MembershipDiscount(models.Model):
    order = models.OneToOneField('customers.Order', on_delete=models.PROTECT, related_name='membership_discount')
    snapshot = models.JSONField()
    selected = models.CharField(max_length=12, choices=[('MEMBERSHIP', 'Thành viên'), ('VOUCHER', 'Voucher'), ('MANUAL', 'Thủ công')])
    amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        default_permissions = ()
        constraints = [models.CheckConstraint(condition=models.Q(amount__gte=0), name='membership_discount_nonnegative')]


class InvoiceRefund(models.Model):
    """Record a refund ALREADY completed outside this system; never calls a provider."""
    invoice = models.ForeignKey('customers.Invoice', on_delete=models.PROTECT, related_name='recorded_refunds')
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    reference = models.CharField(max_length=160, unique=True)
    reason = models.CharField(max_length=1000)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        default_permissions = ()
        permissions = [('record_invoice_refund', 'Ghi nhận hoàn tiền đã đối soát')]
        constraints = [models.CheckConstraint(condition=models.Q(amount__gt=0), name='invoice_refund_positive')]
