from datetime import datetime
import re
from django import forms
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import User
from django.utils import timezone
from .models import Booking, MenuItem, Area, RestaurantTable


class AccountContactForm(forms.Form):
    full_name = forms.CharField(
        label='Họ và tên', required=False, max_length=301,
        widget=forms.TextInput(attrs={'autocomplete': 'name'}),
    )
    email = forms.EmailField(
        label='Thư điện tử', required=False, max_length=254,
        widget=forms.EmailInput(attrs={'autocomplete': 'email'}),
    )

    def __init__(self, user, data=None):
        self.user = user
        self.legacy_parts = None
        # Keep existing POST callers working while the page uses a single input.
        if data is not None and 'full_name' not in data and ('first_name' in data or 'last_name' in data):
            data = data.copy()
            self.legacy_parts = (data.get('first_name', '').strip(), data.get('last_name', '').strip())
            data['full_name'] = ' '.join(part for part in self.legacy_parts if part)
        super().__init__(data, initial={'full_name': user.get_full_name(), 'email': user.email})
        from .rbac import get_assigned_role
        from .account_identity import phone_for
        if get_assigned_role(user) == 'CUSTOMER':
            self.fields['phone'] = forms.CharField(label='Số điện thoại', required=False, max_length=30,
                                                  widget=forms.TextInput(attrs={'autocomplete': 'tel', 'inputmode': 'tel'}))
            self.initial['phone'] = phone_for(user)
            if self.is_bound and 'phone' not in self.data:
                self.data = self.data.copy()
                self.data['phone'] = self.initial['phone']

    def clean(self):
        data = super().clean()
        from .account_identity import normalize_phone, validate_identifiers
        try:
            phone = normalize_phone(data.get('phone'))
            if 'email' in data:
                validate_identifiers(self.user.username, data['email'].strip().lower(), phone, exclude=self.user.pk)
        except forms.ValidationError as error:
            if hasattr(error, 'error_dict'):
                for field, errors in error.message_dict.items():
                    self.add_error(field if field in self.fields else None, errors)
            else:
                self.add_error('phone' if 'phone' in self.fields else None, error)
        return data

    def clean_full_name(self):
        name = ' '.join(self.cleaned_data['full_name'].split())
        if self.legacy_parts is not None:
            if max(map(len, self.legacy_parts)) > 150:
                raise forms.ValidationError('Họ và tên quá dài.')
            self.name_parts = self.legacy_parts
        elif name == ' '.join(self.user.get_full_name().split()):
            self.name_parts = self.user.first_name, self.user.last_name
        elif len(name) <= 150 and (not self.user.last_name or ' ' not in name):
            self.name_parts = name, ''
        else:
            boundary = min(151, len(name))
            first, separator, last = name[:boundary].rpartition(' ')
            last = last + name[boundary:]
            if not separator or len(last) > 150:
                raise forms.ValidationError('Họ và tên quá dài hoặc không thể tách thành hai phần hợp lệ.')
            self.name_parts = first, last
        return name

    def save(self):
        from .account_service import save_personal_contact
        return save_personal_contact(self.user, first_name=self.name_parts[0], last_name=self.name_parts[1],
                                     email=self.cleaned_data['email'], phone=self.cleaned_data.get('phone'))


class CustomerRegistrationForm(UserCreationForm):
    first_name = forms.CharField(label="Họ và tên", max_length=100)
    email = forms.EmailField(label="Email")

    def clean_email(self):
        email = self.cleaned_data['email'].strip().lower()
        from .account_identity import validate_identifiers
        try:
            validate_identifiers(self.cleaned_data.get('username', ''), email, None)
        except forms.ValidationError as error:
            raise forms.ValidationError('Tên đăng nhập hoặc email đã được sử dụng.') from error
        return email

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("first_name", "username", "email", "password1", "password2")


class BookingForm(forms.ModelForm):
    preferred_area = forms.ModelChoiceField(queryset=Area.objects.filter(is_active=True).order_by('name'),required=False,label='Khu vực ưu tiên',empty_label='Bất kỳ khu vực phù hợp')
    class Meta:
        model = Booking
        fields = ("name", "phone", "date", "time", "guests", "note")
        widgets = {
            "date": forms.DateInput(attrs={"type": "date"}),
            "time": forms.TimeInput(attrs={"type": "time"}),
            "guests": forms.NumberInput(attrs={"min": 1, "max": 20}),
            "note": forms.Textarea(attrs={"rows": 3, "placeholder": "Dị ứng thực phẩm, dịp đặc biệt…"}),
        }

    def clean_phone(self):
        phone = self.cleaned_data["phone"].strip()
        if not re.fullmatch(r"\+?[0-9\s().-]{9,20}", phone):
            raise forms.ValidationError("Vui lòng nhập số điện thoại hợp lệ.")
        return phone

    def clean_guests(self):
        guests = self.cleaned_data["guests"]
        if not 1 <= guests <= 20:
            raise forms.ValidationError("Vui lòng chọn từ 1 đến 20 khách.")
        return guests

    def clean(self):
        data = super().clean()
        if data.get("date") and data.get("time"):
            from .booking_service import booking_window
            booking_window(data["date"], data["time"], duration=data.get('duration'))
        return data



class MenuItemForm(forms.ModelForm):
    image = forms.ChoiceField(label="Ảnh hiện có")

    class Meta:
        model = MenuItem
        fields = ('name', 'category', 'price', 'image', 'description', 'is_available')
        widgets = {'description': forms.Textarea(attrs={'rows': 4}), 'price': forms.NumberInput(attrs={'min': '0', 'step': '0.01'})}

    def __init__(self, *args, **kwargs):
        from pathlib import Path
        from django.conf import settings
        super().__init__(*args, **kwargs)
        self.fields['image'].choices = [('', 'Chọn ảnh')] + [
            ('Image/' + p.name, p.name) for p in sorted((settings.BASE_DIR / 'static' / 'Image').iterdir())
            if p.is_file() and p.suffix.lower() in ('.jpg', '.jpeg', '.png', '.webp')]

    def clean_price(self):
        price = self.cleaned_data['price']
        if price is not None and price < 0:
            raise forms.ValidationError("Giá không được âm.")
        return price



class AccountRoleForm(forms.Form):
    from .rbac import ROLES
    role = forms.ChoiceField(label="Vai trò", choices=[(r, r) for r in ROLES])
    is_active = forms.BooleanField(label="Tài khoản đang hoạt động", required=False)


class AreaForm(forms.ModelForm):
    class Meta:
        model = Area
        fields = ('name', 'description', 'is_active')
        error_messages = {'name': {'unique': 'Tên khu vực đã tồn tại.'}}
        widgets = {'description': forms.Textarea(attrs={'rows': 3})}


class RestaurantTableForm(forms.ModelForm):
    class Meta:
        model = RestaurantTable
        fields = ('area', 'code', 'capacity', 'status', 'is_active')
        error_messages = {'code': {'unique': 'Mã bàn đã tồn tại.'}}
        widgets = {'capacity': forms.NumberInput(attrs={'min': 1})}
