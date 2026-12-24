from datetime import date, time
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse
from .account_forms import AccountManagementForm
from .account_identity import normalize_phone
from .account_service import create_account, update_account, delete_account, reset_account_password, activate_account
from .models import AccountContact, AuditLog, Booking, Employee, Position, Order, Invoice, CustomerLoyalty
from .rbac import assign_role, get_assigned_role


class AccountManagementTests(TestCase):
    password = 'Cedar!Falcon#7392River'

    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser('accounts-owner', password=cls.password)
        cls.customer = get_user_model().objects.create_user('accounts-customer', email='customer@example.test', password=cls.password)
        assign_role(cls.customer, 'CUSTOMER')
        cls.staff = get_user_model().objects.create_user('accounts-staff', password=cls.password)
        assign_role(cls.staff, 'STAFF')

    def setUp(self):
        cache.clear()
        self.client.force_login(self.admin)

    def data(self, **extra):
        return {'full_name': 'Nguyễn An', 'username': 'new-account', 'email': 'new@gmail.com',
                'phone': '+84 912 345 678', 'password1': self.password, 'password2': self.password,
                'role': 'CUSTOMER', 'is_active': True, **extra}

    def test_create_detail_list_filters_and_password_hash(self):
        self.assertEqual(AccountManagementForm()['role'].value(), 'CUSTOMER')
        result = self.client.post(reverse('admin_account_add'), self.data())
        self.assertEqual(result.status_code, 302)
        user = get_user_model().objects.get(username='new-account')
        self.assertTrue(user.check_password(self.password))
        self.assertNotEqual(user.password, self.password)
        self.assertEqual(user.account_contact.phone, '0912345678')
        self.assertContains(self.client.get(result.url), '0912345678')
        self.assertContains(self.client.get(reverse('admin_accounts'), {'q': '0912345678', 'role': 'CUSTOMER', 'status': 'active'}), 'new-account')
        self.assertTrue(AuditLog.objects.filter(action='ACCOUNT_CREATED', entity_id=str(user.pk)).exists())

    def test_phone_formats_login_to_same_account(self):
        AccountContact.objects.create(user=self.customer, phone='0912345678')
        browser = Client(HTTP_HOST='127.0.0.1')
        for identifier in [self.customer.username, self.customer.email, '0912345678', '+84 912 345 678', '0084912345678', '84 912345678']:
            with self.subTest(identifier=identifier):
                self.assertEqual(browser.post('/login/', {'username': identifier, 'password': self.password}).status_code, 302)
                self.assertEqual(browser.get('/account/').wsgi_request.user.pk, self.customer.pk)
                browser.post('/logout/')

    def test_duplicate_email_phone_username_and_mismatched_password(self):
        create_account(self.admin, self.data())
        for data in [self.data(username='another', phone='0987654321'),
                     self.data(username='another', email='another@example.test'),
                     self.data(email='another@example.test', phone='0987654321'),
                     self.data(username='another', email='another@example.test', phone='0987654321', password2='mismatch')]:
            self.assertFalse(AccountManagementForm(data).is_valid())
        with self.assertRaises(ValidationError):
            create_account(self.admin, self.data(username='another', email='another@example.test'))

    def test_edit_updates_existing_employee_without_duplicate(self):
        employee = Employee.objects.create(user=self.staff, employee_code='AUTH-NV', full_name='Old',
            position=Position.objects.create(name='Vị trí thử'), hire_date=date(2026, 1, 1), base_salary=0)
        original = employee.pk
        details = self.data(username=self.staff.username, email='staff-new@example.test', full_name='Trần Bình')
        result = self.client.post(reverse('admin_account_edit', args=[self.staff.pk]), details | {'role': 'STAFF'})
        self.assertEqual(result.status_code, 302)
        employee.refresh_from_db()
        self.assertEqual((employee.pk, employee.full_name, employee.phone), (original, 'Trần Bình', '0912345678'))
        self.assertEqual(Employee.objects.filter(user=self.staff).count(), 1)

    def test_delete_unused_and_deactivate_booking_owner_preserves_history(self):
        unused = create_account(self.admin, self.data())
        self.assertTrue(delete_account(self.admin, unused.pk))
        self.assertFalse(get_user_model().objects.filter(pk=unused.pk).exists())
        booking = Booking.objects.create(user=self.customer, name='Khách thử', phone='0912345678',
                                         date=date(2027, 1, 1), time=time(12), guests=2)
        self.assertFalse(delete_account(self.admin, self.customer.pk))
        self.customer.refresh_from_db()
        self.assertFalse(self.customer.is_active)
        self.assertEqual(Booking.objects.get(pk=booking.pk).user_id, self.customer.pk)

    def test_self_delete_and_last_admin_guards(self):
        with self.assertRaises(ValidationError):
            delete_account(self.admin, self.admin.pk)
        with self.assertRaises(ValidationError):
            update_account(self.admin, self.admin.pk, 'ADMIN', False)
        # A locked actor cannot use a stale authenticated object to change others.
        get_user_model().objects.filter(pk=self.admin.pk).update(is_active=False)
        with self.assertRaises(PermissionDenied):
            delete_account(self.admin, self.customer.pk)

    def test_password_reset_revokes_existing_session_and_never_exposes_hash(self):
        browser = Client()
        browser.login(username=self.customer.username, password=self.password)
        new_password = 'Replacement-secure-test-924!'
        reset_account_password(self.admin, self.customer.pk, new_password)
        self.customer.refresh_from_db()
        self.assertTrue(self.customer.check_password(new_password))
        self.assertTrue(browser.get('/account/').wsgi_request.user.is_anonymous)
        page = self.client.get(reverse('admin_account_detail', args=[self.customer.pk]))
        self.assertNotContains(page, self.customer.password)
        self.assertNotIn(new_password, str(list(AuditLog.objects.values('before_data', 'after_data'))))

    def test_locked_account_loses_existing_session_and_login(self):
        browser = Client()
        browser.login(username=self.customer.username, password=self.password)
        update_account(self.admin, self.customer.pk, 'CUSTOMER', False)
        self.assertTrue(browser.get('/account/').wsgi_request.user.is_anonymous)
        self.assertEqual(browser.post('/login/', {'username': self.customer.username, 'password': self.password}).status_code, 200)

    def test_only_admin_and_csrf_post_may_mutate_accounts(self):
        for user in [self.staff, self.customer]:
            self.client.force_login(user)
            for name,args in [('admin_accounts', []), ('admin_account_add', []), ('admin_account_detail', [self.admin.pk]),
                              ('admin_account_edit', [self.admin.pk]), ('admin_account_password', [self.admin.pk])]:
                self.assertEqual(self.client.get(reverse(name, args=args)).status_code, 403)
            self.assertEqual(self.client.post(reverse('admin_account_delete', args=[self.admin.pk])).status_code, 403)
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.admin)
        self.assertEqual(protected.post(reverse('admin_account_add'), self.data()).status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse('admin_account_delete', args=[self.customer.pk])).status_code, 405)

    def test_customer_can_set_own_phone_but_not_role(self):
        self.client.force_login(self.customer)
        response = self.client.post('/account/', {'full_name': 'Khách Hàng', 'email': self.customer.email,
            'phone': '+84 912345678', 'role': 'ADMIN', 'is_superuser': 'on'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(AccountContact.objects.get(user=self.customer).phone, '0912345678')
        self.customer.refresh_from_db()
        self.assertEqual(get_assigned_role(self.customer), 'CUSTOMER')
        self.assertFalse(self.customer.is_superuser)

    def test_phone_alias_collision_and_invalid_inputs(self):
        AccountContact.objects.create(user=self.customer, phone='0912345678')
        other = get_user_model().objects.create_user('+84912345678', password=self.password)
        browser = Client()
        self.assertEqual(browser.post('/login/', {'username': '0912345678', 'password': self.password}).status_code, 200)
        self.assertFalse(AccountManagementForm(self.data(username='other')).is_valid())
        for value in ['123', 'phone', '+84no', '0000000000']:
            with self.assertRaises(ValidationError):
                normalize_phone(value)

    def test_pending_activation_keeps_profile_history_points_and_identity(self):
        self.customer.set_unusable_password()
        self.customer.save(update_fields=['password'])
        booking = Booking.objects.create(user=self.customer, name='Existing profile', phone='0912345678',
                                         date=date(2027, 1, 1), time=time(12), guests=2)
        order = Order.objects.create(customer=self.customer, created_by=self.admin, booking=booking,
                                     order_type='TAKEAWAY', status='COMPLETED', subtotal=100, total_amount=100)
        invoice = Invoice.objects.create(order=order, invoice_number='ACTIVATION-HISTORY', subtotal=100,
                                         discount_amount=0, total_amount=100, status='PAID')
        loyalty = CustomerLoyalty.objects.create(customer=self.customer, points_balance=23, lifetime_points=45)
        same_name = create_account(self.admin, self.data(username='same-name-profile',
            email='same.name@example.test', phone='0987654321'))
        before = get_user_model().objects.count()
        listing = self.client.get(reverse('admin_accounts'), {'status': 'pending'})
        self.assertContains(listing, 'Chưa kích hoạt')
        self.assertContains(listing, self.customer.username)
        data = self.data(username=self.customer.username, email=self.customer.email)
        result = self.client.post(reverse('admin_account_activate', args=[self.customer.pk]), data)
        self.assertEqual(result.status_code, 302)
        self.assertEqual(get_user_model().objects.count(), before)
        self.assertTrue(get_user_model().objects.filter(pk=same_name.pk).exists())
        self.customer.refresh_from_db()
        self.assertTrue(self.customer.check_password(self.password))
        self.assertEqual(Booking.objects.get(pk=booking.pk).user_id, self.customer.pk)
        self.assertEqual(Order.objects.get(pk=order.pk).customer_id, self.customer.pk)
        self.assertEqual(Invoice.objects.get(pk=invoice.pk).order_id, order.pk)
        self.assertEqual(CustomerLoyalty.objects.get(pk=loyalty.pk).points_balance, 23)
        self.assertTrue(AuditLog.objects.filter(action='ACCOUNT_ACTIVATED', entity_id=str(self.customer.pk)).exists())

    def test_activation_does_not_generate_credentials_and_rejects_duplicates(self):
        self.customer.set_unusable_password()
        self.customer.save(update_fields=['password'])
        original = self.customer.password
        endpoint = reverse('admin_account_activate', args=[self.customer.pk])
        page = self.client.get(endpoint)
        self.assertEqual(page.context['form'].initial['email'], self.customer.email)
        self.assertEqual(page.context['form']['password1'].value(), None)
        self.assertEqual(page.context['form'].initial['phone'], '')
        self.client.post(endpoint, {'role': 'CUSTOMER', 'is_active': 'on'})
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.password, original)
        other = create_account(self.admin, self.data(username='other-profile', email='other@example.test'))
        result = self.client.post(endpoint, self.data(username=self.customer.username, email=other.email))
        self.assertEqual(result.status_code, 200)
        self.assertTrue(result.context['form'].errors)
        self.customer.refresh_from_db()
        self.assertFalse(self.customer.has_usable_password())

    def test_activation_is_admin_only_and_repeated_activation_is_rejected(self):
        self.customer.set_unusable_password()
        self.customer.save(update_fields=['password'])
        self.client.force_login(self.staff)
        self.assertEqual(self.client.post(reverse('admin_account_activate', args=[self.customer.pk]),
                                         self.data()).status_code, 403)
        data = self.data(username=self.customer.username, email=self.customer.email)
        activate_account(self.admin, self.customer.pk, data)
        with self.assertRaises(ValidationError):
            activate_account(self.admin, self.customer.pk, data)

    def test_employee_name_and_customer_choices_match_account_listing(self):
        employee = Employee.objects.create(user=self.staff, employee_code='IDENTITY-NV', full_name='Linked Employee',
            position=Position.objects.create(name='Linked position'), hire_date=date(2026, 1, 1), base_salary=0)
        from .business_forms import OrderForm
        field = OrderForm().fields['customer']
        self.assertIn(employee.full_name, field.label_from_instance(self.staff))
        page = self.client.get(reverse('admin_accounts'), {'q': employee.full_name})
        self.assertContains(page, self.staff.username)
        self.assertContains(page, employee.full_name)
        selected = set(field.queryset.values_list('pk', flat=True))
        all_users = set(get_user_model().objects.values_list('pk', flat=True))
        self.assertFalse(selected - all_users)
        self.assertIn(self.customer.pk, selected)
        self.assertNotIn(self.admin.pk, selected)
        self.assertNotIn(self.staff.pk, selected)

    def test_activation_reuses_employee_and_schedule(self):
        from .models import Shift, WorkSchedule
        self.staff.set_unusable_password()
        self.staff.save(update_fields=['password'])
        employee = Employee.objects.create(user=self.staff, employee_code='ACTIVATE-NV', full_name='Existing Employee',
            position=Position.objects.create(name='Existing position'), hire_date=date(2026, 1, 1), base_salary=0)
        shift = Shift.objects.create(name='Existing shift', start_time=time(8), end_time=time(14))
        schedule = WorkSchedule(employee=employee, shift=shift, work_date=date(2027, 1, 1))
        schedule.start_at, schedule.end_at = schedule.window()
        schedule.save()
        before = get_user_model().objects.count()
        activate_account(self.admin, self.staff.pk, self.data(username=self.staff.username,
            email='existing.staff@example.test', full_name=employee.full_name, role='STAFF'))
        self.assertEqual(get_user_model().objects.count(), before)
        self.assertEqual(Employee.objects.get(pk=employee.pk).user_id, self.staff.pk)
        self.assertEqual(WorkSchedule.objects.get(pk=schedule.pk).employee_id, employee.pk)


class AccountConcurrencyTests(TransactionTestCase):
    def test_concurrent_registration_does_not_duplicate_email(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from django.db import connections
        from django.contrib.auth.models import Group
        get_user_model().objects.create_superuser('registration-owner', password='Registration-owner-924!')
        Group.objects.get_or_create(name='CUSTOMER')
        barrier = Barrier(2)

        def register(index):
            connections.close_all()
            try:
                barrier.wait(timeout=10)
                return Client().post('/register/', {'first_name': 'New Customer',
                    'username': f'parallel-register-{index}', 'email': 'same@example.test',
                    'password1': 'Registration-customer-924!', 'password2': 'Registration-customer-924!'}).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(register, range(2)))
        self.assertCountEqual(results, [200, 302])
        self.assertEqual(get_user_model().objects.filter(email='same@example.test').count(), 1)

    def test_concurrent_deactivations_keep_an_active_admin(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from django.db import connections
        first = get_user_model().objects.create_user('admin-one', password='Concurrent-auth-924!')
        second = get_user_model().objects.create_user('admin-two', password='Concurrent-auth-924!')
        for user in (first, second):
            assign_role(user, 'ADMIN')
        barrier = Barrier(2)

        def deactivate(pair):
            connections.close_all()
            try:
                actor, target = pair
                barrier.wait(timeout=10)
                try:
                    update_account(actor, target.pk, 'ADMIN', False)
                    return 'changed'
                except (PermissionDenied, ValidationError):
                    return 'rejected'
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(deactivate, [(first, second), (second, first)]))
        self.assertCountEqual(results, ['changed', 'rejected'])
        self.assertEqual(get_user_model().objects.filter(is_active=True).count(), 1)
