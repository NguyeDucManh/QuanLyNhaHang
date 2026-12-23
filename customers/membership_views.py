import uuid
from collections import Counter
from decimal import Decimal
from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import render, redirect, get_object_or_404
from .models import CustomerLoyalty, LoyaltyTransaction, MembershipDiscount, Invoice
from .rbac import role_required, capability_required, has_capability
from . import membership_service as service


def customer_accounts():
    return get_user_model().objects.exclude(is_superuser=True).exclude(groups__name__in=['ADMIN', 'MANAGER', 'STAFF']).distinct()


@role_required('ADMIN', 'MANAGER')
@capability_required('customers.view_customerloyalty')
def members(request):
    users = customer_accounts().order_by('username', 'pk')
    query = request.GET.get('q', '').strip()
    if query:
        users = users.filter(Q(username__icontains=query)|Q(first_name__icontains=query)|Q(last_name__icontains=query))
    tiers, _ = service.policy()
    tiers = [{**row, 'name': row.get('name') or service.tier_name(row['tier'])}
             for row in tiers if row.get('active', True)]
    summaries = service.spend_summaries(users.values_list('pk', flat=True))
    distribution = Counter(service.status(pk, summary=summary, tiers=tiers)['tier']
                           for pk, summary in summaries.items())
    selected = request.GET.get('tier', '')
    if selected in {row['tier'] for row in tiers}:
        ids = [pk for pk, summary in summaries.items() if service.status(pk, summary=summary, tiers=tiers)['tier'] == selected]
        users = users.filter(pk__in=ids)
    page = Paginator(users, 20).get_page(request.GET.get('page'))
    summaries = service.spend_summaries([user.pk for user in page])
    accounts = {row.customer_id: row for row in CustomerLoyalty.objects.filter(customer_id__in=summaries)}
    rows = [{'customer': user, 'member': service.status(user.pk, summary=summaries[user.pk], tiers=tiers),
        'account': accounts.get(user.pk)} for user in page]
    return render(request, 'admin/membership/members.html', {'admin_page': 'loyalty', 'rows': rows, 'pagination': page,
        'member_kpis': [('Tổng thành viên', sum(distribution.values()))] + [(tier['name'], distribution[tier['tier']]) for tier in tiers],
        'tiers': tiers, 'selected_tier': selected, 'query': query, 'enabled': service.enabled(),
        'can_policy': has_capability(request.user, 'customers.manage_membership_policy')})


@role_required('ADMIN', 'MANAGER')
@capability_required('customers.view_customerloyalty')
def member_detail(request, pk):
    customer = get_object_or_404(customer_accounts(), pk=pk)
    return render(request, 'admin/membership/detail.html', {'admin_page': 'loyalty', 'customer': customer,
        'member': service.status(customer.pk), 'account': CustomerLoyalty.objects.filter(customer=customer).first(),
        'ledger': Paginator(LoyaltyTransaction.objects.filter(customer=customer), 20).get_page(request.GET.get('page')),
        'discounts': MembershipDiscount.objects.filter(order__customer=customer).select_related('order').order_by('-pk')[:30] if service.readable() else [],
        'request_key': uuid.uuid4(), 'can_adjust': has_capability(request.user, 'customers.adjust_customerloyalty')})


class TierForm(forms.Form):
    tier = forms.RegexField(r'^[A-Z][A-Z0-9_]{0,11}$', label='Mã hạng', max_length=12)
    name = forms.CharField(label='Tên hiển thị', max_length=60)
    minimum = forms.DecimalField(label='Chi tiêu từ (đ)', min_value=0, max_value=Decimal('999999999999'), decimal_places=2)
    percent = forms.DecimalField(label='Giảm giá (%)', min_value=0, max_value=100, decimal_places=2)
    points_multiplier = forms.DecimalField(label='Hệ số tích điểm', min_value=0, max_value=10, decimal_places=2, initial=1)
    active = forms.BooleanField(label='Đang áp dụng', required=False, initial=True)
    benefits = forms.CharField(label='Quyền lợi', required=False, max_length=2000, widget=forms.Textarea(attrs={'rows': 2}))


@role_required('ADMIN', 'MANAGER')
@capability_required('customers.manage_membership_policy')
def policy(request):
    from collections import Counter
    from .models import CustomerLoyalty, MembershipPolicy

    tiers, revision = service.policy()
    initial = [{'name': service.tier_name(row['tier']), 'points_multiplier': 1, 'active': True, **row}
               for row in tiers]
    tier_set = forms.formset_factory(TierForm, extra=1, max_num=20, validate_max=True)
    formset = tier_set(request.POST or None, initial=initial)
    preview = None
    if request.method == 'POST' and formset.is_valid():
        values = [{key: str(value) if isinstance(value, Decimal) else value for key, value in row.items()}
                  for row in formset.cleaned_data if row]
        values.sort(key=lambda row: Decimal(row['minimum']))
        try:
            if request.POST.get('action') == 'preview':
                MembershipPolicy(tiers=values).clean()
                customers = CustomerLoyalty.objects.values_list('customer_id', flat=True)
                summaries = service.spend_summaries(customers)
                preview = Counter(service.status(pk, summary=summary, tiers=values)['tier_name']
                                  for pk, summary in summaries.items())
            else:
                service.save_policy(values, actor=request.user)
        except ValidationError as error:
            messages.error(request, '; '.join(error.messages))
        else:
            if preview is None:
                messages.success(request, 'Đã lưu chính sách. Ưu đãi đã chốt trên hóa đơn cũ được giữ nguyên.')
                return redirect('membership_policy')
    return render(request, 'admin/membership/policy.html', {'admin_page': 'loyalty', 'formset': formset,
        'revision': revision, 'enabled': service.enabled(), 'preview': list(preview.items()) if preview is not None else None})


class RefundForm(forms.Form):
    amount = forms.DecimalField(label='Số tiền đã hoàn', min_value=Decimal('.01'), decimal_places=2, max_digits=14)
    reference = forms.CharField(label='Mã đối soát duy nhất', max_length=160)
    reason = forms.CharField(label='Lý do và bằng chứng đối soát', max_length=1000, widget=forms.Textarea)
    confirm_completed = forms.BooleanField(label='Tôi xác nhận tiền đã được hoàn và đối soát bên ngoài hệ thống')


@role_required('ADMIN', 'MANAGER')
@capability_required('customers.record_invoice_refund')
@capability_required('customers.view_invoice')
@capability_required('customers.view_payment')
def refund(request, pk):
    invoice = get_object_or_404(Invoice, pk=pk)
    form = RefundForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        values = form.cleaned_data.copy();values.pop('confirm_completed')
        try:
            service.record_refund(invoice.pk, actor=request.user, **values)
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, 'Đã ghi sổ hoàn tiền đã đối soát. Không gửi lệnh hoàn tiền tới Stripe/ngân hàng.')
            return redirect('admin_invoice_detail', pk=pk)
    return render(request, 'admin/membership/refund.html', {'admin_page': 'payments', 'invoice': invoice, 'form': form, 'enabled': service.enabled()})
