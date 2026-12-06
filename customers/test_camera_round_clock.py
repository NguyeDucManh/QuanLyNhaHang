from datetime import date,time,timedelta
from unittest.mock import patch
import json
from django.test import TestCase,override_settings
from django.utils import timezone
from django.urls import reverse
from django.core.exceptions import ValidationError
from .test_reference_attendance_20261119 import WeekAssignmentsTests
from .test_module07 import Module07Fixtures
from .models import Shift,WorkSchedule,Attendance,FaceProfile,FaceEmbedding,Payroll
from .staff_week_assignment import round_clock_shifts,window,hours_by_week,preview_round_clock_week,apply_round_clock_week
from .personnel_service import punch


class RoundClockTests(WeekAssignmentsTests):
    def test_preview_and_apply_preserve_old_shifts_and_future_roster_is_fair(self):
        before=list(Shift.objects.order_by('pk').values())
        with patch('django.utils.timezone.localdate',return_value=date(2026,11,19)):
            plan=preview_round_clock_week(date(2026,11,23))
            self.assertEqual(len(plan['rows']),21);self.assertFalse(plan['missing'])
            self.assertEqual(list(Shift.objects.order_by('pk').values()),before)
            _,created=apply_round_clock_week(date(2026,11,23),actor=self.admin)
            self.assertEqual(len(created),21)
            _,again=apply_round_clock_week(date(2026,11,23),actor=self.admin);self.assertFalse(again)
            with self.assertRaises(ValidationError):apply_round_clock_week(date(2026,11,16),actor=self.admin)
        self.assertEqual(list(Shift.objects.filter(pk__in=[v['id'] for v in before]).order_by('pk').values()),before)
        totals=[v['total'] for v in plan['staff']];self.assertLessEqual(max(totals)-min(totals),1)
        for row in WorkSchedule.objects.all():self.assertEqual(row.end_at-row.start_at,timedelta(hours=8))
        self.assertFalse(Attendance.objects.exists());self.assertFalse(Payroll.objects.exists())

    def test_windows_cover_exactly_24h_without_overlap_and_week_boundary_hours(self):
        shifts=round_clock_shifts();day=date(2026,11,29)
        spans=[window(day,s) for s in shifts]
        self.assertEqual(spans[0][1],spans[1][0]);self.assertEqual(spans[1][1],spans[2][0])
        self.assertEqual(spans[-1][1]-spans[0][0],timedelta(hours=24))
        self.assertEqual(timezone.localtime(spans[2][1]).date(),date(2026,11,30))
        self.assertEqual(sum(hours_by_week(spans).values()),24)


@override_settings(FACEID_REQUIRE_LIVENESS=False)
class CameraPreviewAndSimulationTests(Module07Fixtures,TestCase):
    @classmethod
    def setUpTestData(cls):cls.initialize()
    def setUp(self):
        self.personnel();self.profile=FaceProfile.objects.create(employee=self.employee,model_version='test-only')
        FaceEmbedding.objects.create(profile=self.profile,vector=[1.,0.],image_hash='fixture')
        self.client.force_login(self.staff)
    def test_preview_works_without_schedule_but_real_punch_cannot_write(self):
        with patch('customers.final_views.verify_identity',return_value=(self.profile,.9)):
            response=self.client.post(reverse('face_self_test'),json.dumps({'frames':['test'],'challenge':'fixture'}),content_type='application/json')
        self.assertEqual(response.status_code,200);self.assertTrue(response.json()['success'])
        self.assertFalse(Attendance.objects.exists())
        self.assertEqual(self.client.post(reverse('secure_attendance'),json.dumps({'schedule':999,'action':'in'}),content_type='application/json').status_code,403)
    @override_settings(DEBUG=True,ON_RENDER=False)
    def test_development_simulation_verifies_face_without_attendance(self):
        with patch('customers.final_views.verify_identity',return_value=(self.profile,.9)) as verify:
            response=self.client.post(reverse('face_simulation_verify'),json.dumps({'frames':['test'],'challenge':'fixture'}),content_type='application/json')
        self.assertEqual(response.status_code,200);self.assertTrue(response.json()['simulation']);self.assertFalse(response.json()['attendance_written']);verify.assert_called_once()
        self.assertFalse(Attendance.objects.exists())
        with patch('customers.final_views.verify_identity',side_effect=ValidationError('Khuôn mặt không khớp.')):
            self.assertEqual(self.client.post(reverse('face_simulation_verify'),'{}',content_type='application/json').status_code,400)
        self.assertFalse(Attendance.objects.exists())
    def test_simulation_is_unavailable_in_production_even_if_requested_directly(self):
        for debug,render in [(False,False),(True,True)]:
            with override_settings(DEBUG=debug,ON_RENDER=render):
                self.assertEqual(self.client.post(reverse('face_simulation_verify'),'{}',content_type='application/json').status_code,404)
        self.assertFalse(Attendance.objects.exists())
    def test_midnight_punch_and_duplicate_protection(self):
        day=timezone.localdate()+timedelta(days=1)
        shift=Shift.objects.create(name='Night boundary',start_time=time(16),end_time=time(0))
        a,b=window(day,shift);row=WorkSchedule.objects.create(employee=self.employee,shift=shift,work_date=day,start_at=a,end_at=b,status='APPROVED')
        with patch('django.utils.timezone.now',return_value=a):
            punch(row.pk,'in',actor=self.staff)
            with self.assertRaises(ValidationError):punch(row.pk,'in',actor=self.staff)
        with patch('django.utils.timezone.now',return_value=b):
            result=punch(row.pk,'out',actor=self.staff)
            self.assertEqual(result.working_hours,8)
            with self.assertRaises(ValidationError):punch(row.pk,'out',actor=self.staff)
