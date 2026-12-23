from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import Permission
from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse

from .attendance_status import worked_time_label
from .models import OrderItem
from .test_module04 import KitchenFixtures
from .test_module07 import Module07Fixtures


class FaceWorkspaceTests(Module07Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.initialize()

    def test_own_quality_uses_staff_namespace_and_csrf(self):
        self.personnel()
        browser = Client(HTTP_HOST='127.0.0.1', enforce_csrf_checks=True)
        browser.force_login(self.staff)
        browser.cookies['staff_sessionid'] = browser.cookies['sessionid'].value
        page = browser.get('/staff-area' + reverse('face_attendance'))
        self.assertContains(page, 'data-quality-url="/staff-area/work/faceid/quality/"')
        endpoint = '/staff-area' + reverse('face_self_quality')
        self.assertEqual(browser.post(endpoint, {}, content_type='application/json').status_code, 403)
        csrf = browser.cookies['staff_csrftoken'].value
        with patch('customers.ai.face.facenet_service.engine') as engine:
            engine.return_value.process.return_value = ([], {'face_width': 200}, '')
            self.assertEqual(browser.post(endpoint, {}, content_type='application/json', HTTP_X_CSRFTOKEN=csrf).status_code, 200)
            forbidden = '/staff-area' + reverse('face_quality')
            self.assertEqual(browser.post(forbidden, {}, content_type='application/json', HTTP_X_CSRFTOKEN=csrf).status_code, 403)
        self.assertNotContains(page, reverse('admin_kitchen'))

    def test_staff_management_routes_denied_even_with_model_permission(self):
        self.staff.user_permissions.add(*Permission.objects.filter(
            content_type__app_label='customers', codename__in=['view_employee', 'view_ingredient', 'view_payroll'],
        ))
        self.client.force_login(self.staff)
        for route, args in (
            ('module07_list', ['employee']), ('admin_ingredients', []),
            ('admin_reports', []), ('ai_schedules', []), ('location_settings', []),
        ):
            self.assertEqual(self.client.get(reverse(route, args=args)).status_code, 403, route)
        self.assertEqual(self.client.get(reverse('staff_home')).status_code, 200)

    def test_staff_pos_waitlist_keeps_existing_capability_gate(self):
        browser = Client(HTTP_HOST='127.0.0.1')
        browser.force_login(self.staff)
        browser.cookies['staff_sessionid'] = browser.cookies['sessionid'].value
        url = '/staff-area' + reverse('waitlist_management')
        permission = Permission.objects.get(
            content_type__app_label='customers', codename='view_bookingwaitlist',
        )
        self.staff.user_permissions.add(permission)
        self.assertEqual(browser.get(url).status_code, 200)
        self.staff.user_permissions.remove(permission)
        self.staff.groups.get(name='STAFF').permissions.remove(permission)
        self.assertEqual(browser.get(url).status_code, 403)


class KitchenWorkspacePolicyTests(KitchenFixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.initialize()

    def test_only_admin_can_confirm_ready_and_served(self):
        order = self.confirmed()
        item = order.items.first()
        ready = reverse('admin_kitchen_item_status', args=[order.pk, item.pk])
        served = reverse('admin_order_item_served', args=[order.pk, item.pk])
        for actor in (self.staff, self.manager):
            self.client.force_login(actor)
            self.assertEqual(self.client.get(reverse('admin_kitchen')).status_code, 403)
            self.assertEqual(self.client.post(ready, {'status': 'READY'}).status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse('admin_kitchen')).status_code, 200)
        self.assertEqual(self.client.post(ready, {'status': 'READY'}).status_code, 302)
        for actor in (self.staff, self.manager):
            self.client.force_login(actor)
            self.assertEqual(self.client.post(served).status_code, 403)
            self.assertContains(self.client.get(reverse('admin_order_detail', args=[order.pk])), 'Chờ phục vụ')
        self.client.force_login(self.admin)
        self.assertEqual(self.client.post(served).status_code, 302)
        self.assertTrue(OrderItem.objects.get(pk=item.pk).extras.get('served_at'))


class WorkedTimeTests(SimpleTestCase):
    def test_display_rounds_to_minutes(self):
        self.assertEqual(worked_time_label(Decimal('6.0')), '6 giờ')
        self.assertEqual(worked_time_label(Decimal('5.833333333333333333333')), '5 giờ 50 phút')
        self.assertEqual(worked_time_label(Decimal('6.5')), '6 giờ 30 phút')
