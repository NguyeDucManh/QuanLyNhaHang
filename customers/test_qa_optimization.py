"""Query regressions and access boundaries, using only Django's test database."""
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import connection
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from .context_processors import customer_context
from .control_center import snapshot
from .models import AuditLog, Booking, BookingDeposit, RestaurantTable
from .rbac import get_role, management_access
from .test_business import BusinessData


class QueryOptimizationTests(BusinessData, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.initialize()

    def request(self, user):
        request = RequestFactory().get('/management/')
        request.user, request.session = user, {}
        return request

    def test_access_resolves_role_once_and_observes_revocation(self):
        with patch('customers.rbac.get_role', wraps=get_role) as role:
            self.assertTrue(management_access(self.manager)['view_tables'])
            self.assertEqual(role.call_count, 1)
        self.manager.groups.clear()
        fresh = get_user_model().objects.get(pk=self.manager.pk)
        self.assertFalse(management_access(fresh)['view_tables'])
        fresh.groups.add(Group.objects.get(name='STAFF'), Group.objects.get(name='MANAGER'))
        self.assertIsNone(management_access(fresh)['role'])
        self.assertFalse(management_access(fresh)['view_tables'])
        fresh.is_active = False
        self.assertFalse(management_access(fresh)['view_tables'])

    def test_table_summary_uses_one_query_and_preserves_inactive_counts(self):
        RestaurantTable.objects.create(code='QA-O', area=self.area, capacity=2, status='OCCUPIED')
        RestaurantTable.objects.create(code='QA-M', area=self.area, capacity=2, status='MAINTENANCE')
        RestaurantTable.objects.create(code='QA-I', area=self.area, capacity=2, is_active=False)
        with CaptureQueriesContext(connection) as captured:
            result = customer_context(self.request(self.admin))['table_summary']
        table_queries = [q for q in captured if 'customers_restauranttable' in q['sql']]
        self.assertEqual(len(table_queries), 1)
        self.assertEqual(result, dict(total=4, available=1, occupied=1, maintenance=1, inactive=1))
        masked = customer_context(self.request(self.customer))['table_summary']
        self.assertEqual(masked, dict(total=0, available=0, occupied=0, maintenance=0, inactive=0))

    def test_batched_audits_preserve_latest_outcome_and_permission_boundary(self):
        future = timezone.localtime() + timedelta(days=2)
        for pk in (15, 16, 17):
            booking = Booking.objects.create(pk=pk, user=self.customer, name='QA fixture',
                phone='0912345678', date=future.date(), time=future.time(), guests=2,
                status='PENDING_DEPOSIT', table=self.table, start_time=future,
                end_time=future + timedelta(hours=2))
            deposit = BookingDeposit.objects.create(booking=booking, customer=self.customer,
                amount=200000, expires_at=future)
            for action, payload in [('DEPOSIT_FAILED', {}),
                    ('STRIPE_WEBHOOK_PROCESSED', {'outcome': 'old', 'event_id': 'old'}),
                    ('DEPOSIT_FORFEITED', {}),
                    ('STRIPE_WEBHOOK_PROCESSED', {'outcome': 'latest', 'event_id': 'new'})]:
                AuditLog.objects.create(entity_type='BookingDeposit', entity_id=str(deposit.pk),
                    action=action, after_data=payload)
        with CaptureQueriesContext(connection) as captured:
            result = snapshot(self.request(self.admin))
        self.assertEqual(sum('customers_auditlog' in q['sql'] for q in captured), 1)
        self.assertEqual(len(result['bookings']), 3)
        for row in result['bookings']:
            self.assertEqual((row['webhook'], row['webhook_event'], row['forfeited']),
                             ('latest', 'new', True))
        self.assertNotIn('bookings', snapshot(self.request(self.customer)))
