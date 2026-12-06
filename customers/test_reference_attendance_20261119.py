import json
from datetime import datetime,date,time,timedelta
from unittest.mock import patch
from io import StringIO
from django.core.management import call_command
from django.core.exceptions import ValidationError
from django.test import TestCase,RequestFactory,override_settings
from django.utils import timezone
from django.urls import reverse
from .test_module07 import Module07Fixtures
from .models import Employee,Position,Shift,WorkSchedule,Attendance,FaceProfile,FaceEmbedding,RecipeReference,Ingredient,RestaurantInfo
from .staff_portal import week_context
from .staff_week_assignment import preview_staff_weeks,apply_staff_weeks


class ReferencePageTests(Module07Fixtures,TestCase):
    @classmethod
    def setUpTestData(cls):cls.initialize()
    def test_manager_and_admin_can_view_search_and_detail_but_staff_cannot(self):
        call_command('seed_reference_expansion',apply=True,stdout=StringIO())
        self.assertEqual(RecipeReference.objects.count(),50)
        for user in (self.admin,self.manager):
            self.client.force_login(user);page=self.client.get(reverse('recipe_references'));self.assertEqual(page.status_code,200);self.assertEqual(page.context['total'],50)
            self.assertEqual(self.client.get(reverse('recipe_reference_detail',args=[RecipeReference.objects.first().pk])).status_code,200)
            self.assertEqual(self.client.get(reverse('recipe_references'),{'q':'không có công thức này'}).context['pagination'].paginator.count,0)
        self.client.force_login(self.staff);self.assertEqual(self.client.get(reverse('recipe_references')).status_code,403)
    def test_existing_ingredient_unit_and_stock_are_preserved(self):
        old=Ingredient.objects.create(code='OWNER-GA',name='Thịt gà',unit='g',current_stock=777,minimum_stock=5)
        call_command('seed_reference_expansion',apply=True,stdout=StringIO());old.refresh_from_db();self.assertEqual((old.unit,old.current_stock,old.minimum_stock),('g',777,5));self.assertEqual(Ingredient.objects.filter(name='Thịt gà').count(),1)


class WeekAssignmentsTests(Module07Fixtures,TestCase):
    @classmethod
    def setUpTestData(cls):cls.initialize()
    def setUp(self):
        from django.contrib.auth.models import User,Group
        position=Position.objects.create(name='Phục vụ')
        self.people=[]
        for i in range(6):
            user=User.objects.create_user('week-staff-'+str(i));user.groups.add(Group.objects.get(name=('ADMIN','MANAGER','STAFF')[i%3]));self.people.append(Employee.objects.create(user=user,employee_code='W'+str(i),full_name='Staff '+str(i),position=position,hire_date=date(2026,1,1),base_salary=0))
        for name,a,b in [('Sáng',8,14),('Chiều',14,20),('Tối',17,23)]:Shift.objects.create(name=name,start_time=time(a),end_time=time(b),required_staff=1)
        RestaurantInfo.objects.create(name='Test only',address='Test',opening_time=time(8),closing_time=time(23))
    def test_two_weeks_fair_approved_idempotent_without_attendance(self):
        plan=preview_staff_weeks(date(2026,11,19));self.assertEqual((plan['start'],plan['end']),(date(2026,11,9),date(2026,11,22)));self.assertEqual(len(plan['rows']),42);self.assertFalse(plan['missing'])
        self.assertLessEqual(max(v['total'] for v in plan['staff'])-min(v['total'] for v in plan['staff']),2)
        _,created=apply_staff_weeks(date(2026,11,19),actor=self.admin);self.assertEqual(len(created),42);self.assertEqual(WorkSchedule.objects.filter(status='APPROVED',approved_by=self.admin,approved_at__isnull=False).count(),42);self.assertFalse(Attendance.objects.exists())
        _,again=apply_staff_weeks(date(2026,11,19),actor=self.admin);self.assertEqual(again,[])
    def test_default_current_week_and_explicit_old_week_are_scoped(self):
        request=RequestFactory().get('/work/?tab=schedule');request.user=self.people[0].user
        with patch('customers.staff_portal.timezone.localdate',return_value=date(2026,11,19)):
            result=week_context(request);self.assertEqual(result['week_start'],date(2026,11,16));self.assertEqual(result['week_end'],date(2026,11,22))
        request=RequestFactory().get('/work/',{'week':'2026-10-19'});request.user=self.people[0].user;self.assertEqual(week_context(request)['week_start'],date(2026,10,19))


@override_settings(FACEID_REQUIRE_LIVENESS=False)
class FaceOnlyRolesTests(Module07Fixtures,TestCase):
    @classmethod
    def setUpTestData(cls):cls.initialize()
    def setUp(self):self.personnel();self.row=self.approved_schedule()
    def test_admin_manager_staff_punch_without_gps_with_real_schedule_checks(self):
        from .attendance_status import punch_state
        for index,user in enumerate((self.admin,self.manager,self.staff)):
            with self.subTest(role=user.username):
                if user.pk==self.staff.pk:e=self.employee
                else:e=Employee.objects.create(user=user,employee_code='ROLE'+str(index),full_name=user.username,position=self.position,hire_date=self.day,base_salary=0)
                row=self.row if user.pk==self.staff.pk else WorkSchedule.objects.create(employee=e,shift=self.shift,work_date=self.day,start_at=self.row.start_at,end_at=self.row.end_at,status='APPROVED',approved_by=self.admin,approved_at=timezone.now())
                profile=FaceProfile.objects.create(employee=e,model_version='test-only');FaceEmbedding.objects.create(profile=profile,vector=[1.,0.],image_hash='fixture')
                self.client.force_login(user)
                evidence={'similarity':.9,'threshold':.8,'threshold_type':'TEST','liveness':False}
                with patch('customers.ai.face.face_enrollment_service.verify_identity',return_value=(profile,.9)),patch('customers.ai.face.policy.face_result',return_value=evidence):
                    for action,instant in [('in',row.start_at),('out',row.end_at)]:
                        with patch('django.utils.timezone.now',return_value=instant):
                            response=self.client.post(reverse('secure_attendance'),json.dumps({'schedule':row.pk,'action':action,'frames':['test-only'],'location':{'latitude':-90,'longitude':0,'accuracy':99999}}),content_type='application/json');self.assertEqual(response.status_code,200,response.content)
                            state=self.client.get(reverse('attendance_status')).json();self.assertEqual(state['config']['mode'],'FACE_ONLY')
                            self.assertFalse(state['schedules'][0]['can_check_in'])
                    with patch('django.utils.timezone.now',return_value=row.end_at):self.assertEqual(self.client.post(reverse('secure_attendance'),json.dumps({'schedule':row.pk,'action':'out'}),content_type='application/json').status_code,400)
                self.assertEqual(Attendance.objects.filter(work_schedule=row).count(),1)
    def test_no_schedule_unapproved_wrong_owner_and_wrong_face_are_rejected(self):
        self.client.force_login(self.staff)
        self.row.status='DRAFT';self.row.save();
        with patch('django.utils.timezone.now',return_value=self.row.start_at):self.assertEqual(self.client.post(reverse('secure_attendance'),json.dumps({'schedule':self.row.pk,'action':'in'}),content_type='application/json').status_code,400)
        self.assertFalse(Attendance.objects.exists())
    def test_wrong_account_and_nonmatching_identity_are_denied(self):
        other=Employee.objects.create(user=self.manager,employee_code='OTHER-REAL',full_name='Manager',position=self.position,hire_date=self.day,base_salary=0)
        self.client.force_login(self.manager)
        with patch('django.utils.timezone.now',return_value=self.row.start_at):self.assertEqual(self.client.post(reverse('secure_attendance'),json.dumps({'schedule':self.row.pk,'action':'in'}),content_type='application/json').status_code,403)
        own_profile=FaceProfile.objects.create(employee=self.employee,model_version='test-only');FaceEmbedding.objects.create(profile=own_profile,vector=[1.,0.],image_hash='fixture-own')
        other_profile=FaceProfile.objects.create(employee=other,model_version='test-only');self.client.force_login(self.staff)
        with patch('django.utils.timezone.now',return_value=self.row.start_at),patch('customers.ai.face.face_enrollment_service.verify_identity',return_value=(other_profile,.99)):
            self.assertEqual(self.client.post(reverse('secure_attendance'),json.dumps({'schedule':self.row.pk,'action':'in'}),content_type='application/json').status_code,403)
        self.assertFalse(Attendance.objects.exists())
