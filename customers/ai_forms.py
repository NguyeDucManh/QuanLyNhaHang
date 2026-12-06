from datetime import timedelta
from django import forms
from django.utils import timezone
from .models import Position, Shift
from .ga_service import shift_window


class ShiftDemandForm(forms.Form):
    work_date = forms.DateField(label='Ngày', widget=forms.DateInput(attrs={'type': 'date'}))
    shift = forms.ModelChoiceField(Shift.objects.filter(is_active=True), label='Ca', empty_label='Chọn ca')
    position = forms.ModelChoiceField(Position.objects.filter(is_active=True), label='Chức vụ', empty_label='Chọn chức vụ')
    required_staff = forms.IntegerField(label='Số người cần', min_value=1, max_value=100)

    def clean(self):
        data = super().clean()
        day, shift = data.get('work_date'), data.get('shift')
        if day and shift:
            start, end = shift_window(day, shift)
            if start <= timezone.now() or day > timezone.localdate() + timedelta(days=90):
                self.add_error('work_date', 'Chọn ca chưa bắt đầu trong 90 ngày tới.')
            if end - start >= timedelta(hours=24):
                self.add_error('shift', 'Ca không được kéo dài 24 giờ.')
        return data

class GAForm(forms.Form):
    start_date=forms.DateField(label='Ngày bắt đầu',widget=forms.DateInput(attrs={'type':'date'}))
    end_date=forms.DateField(label='Ngày kết thúc',widget=forms.DateInput(attrs={'type':'date'}))
    population_size=forms.IntegerField(label='Kích thước quần thể',min_value=4,max_value=200,initial=50)
    generations=forms.IntegerField(label='Số thế hệ',min_value=1,max_value=300,initial=80)
    mutation_rate=forms.FloatField(label='Tỷ lệ đột biến',min_value=0,max_value=1,initial=.08)
    crossover_rate=forms.FloatField(label='Tỷ lệ lai ghép',min_value=0,max_value=1,initial=.8)
    random_seed=forms.IntegerField(label='Giá trị khởi tạo ngẫu nhiên',min_value=0,max_value=2**32-1,initial=42)
    def __init__(self,*args,**kwargs):
        if args and args[0] is not None and args[0].get('registered_only') == 'yes':
            data = args[0].copy()
            for name in ('population_size','generations','mutation_rate','crossover_rate','random_seed'):
                data.setdefault(name, str(self.base_fields[name].initial))
            args = (data, *args[1:])
        super().__init__(*args,**kwargs)
        self.fields['start_date'].initial=timezone.localdate()+timedelta(days=1)
        self.fields['end_date'].initial=timezone.localdate()+timedelta(days=7)
    def clean(self):
        data=super().clean();start=data.get('start_date');end=data.get('end_date')
        limit = 21 if self.data.get('registered_only') == 'yes' else 14
        if start and end and (start<timezone.localdate() or end<start or (end-start).days>=limit):raise forms.ValidationError(f'Chọn từ hôm nay, tối đa {limit} ngày.')
        return data
