"""Explicit localhost load acceptance on a Django-managed test database."""
import csv
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from math import ceil
from pathlib import Path
from statistics import mean
from threading import Barrier, BoundedSemaphore
from time import perf_counter
from uuid import uuid4

import requests
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import Client, LiveServerTestCase, override_settings
from django.test.testcases import LiveServerThread
from django.urls import reverse
from django.utils import timezone

from .models import Area, Booking, BookingDeposit, Order, RecipeIngredient, RestaurantTable, StockMovement, TableOrderSubmission
from .test_business import BusinessData


class AcceptanceHTTPServer(LiveServerThread.server_class):
    request_queue_size = 256


class AcceptanceHTTPThread(LiveServerThread):
    server_class = AcceptanceHTTPServer


@override_settings(BOOKING_DEPOSIT_REQUIRED=True, BOOKING_DEPOSIT_TYPE='FIXED',
                   BOOKING_DEPOSIT_VALUE='200000', SECURE_SSL_REDIRECT=False,
                   CSRF_COOKIE_SECURE=False, SESSION_COOKIE_SECURE=False)
class BookingGroupHTTPAcceptance(BusinessData, LiveServerTestCase):
    host = '127.0.0.1'
    server_thread_class = AcceptanceHTTPThread

    def test_booking_load(self):
        server = self.server_thread.httpd
        application = server.get_app()
        workers = BoundedSemaphore(24)

        def limited_application(environ, start_response):
            with workers:
                response = application(environ, start_response)
                try:
                    yield from response
                finally:
                    response.close()

        server.set_app(limited_application)
        area = Area.objects.create(name='HTTP acceptance')
        tables = list(RestaurantTable.objects.bulk_create([
            RestaurantTable(area=area, code=f'HTTP-{i:02}', capacity=4) for i in range(20)
        ]))
        user_model = get_user_model()
        users = user_model.objects.bulk_create([
            user_model(username=f'http-acceptance-{i}') for i in range(100)
        ])
        group, _ = Group.objects.get_or_create(name='CUSTOMER')
        group.user_set.add(*users)
        accounts = []
        for user in users:
            client = Client(HTTP_HOST=self.host)
            client.force_login(user)
            key = client.cookies[settings.SESSION_COOKIE_NAME].value
            client.cookies['customer_sessionid'] = key
            self.assertEqual(client.get('/booking/?view=new').status_code, 200)
            accounts.append((key, client.cookies['customer_csrftoken'].value))

        scenarios = [
            ('three_tables', [tables[:3]], 1, 3),
            ('twenty_tables', [tables], 1, 20),
            ('twenty_distinct', [[table] for table in tables], 20, 20),
            ('twenty_one_table', [[tables[0]]] * 20, 1, 1),
            ('fifty_twenty_tables', [[tables[i % 20]] for i in range(50)], 20, 20),
            ('hundred_twenty_tables', [[tables[i % 20]] for i in range(100)], 20, 20),
            ('overlapping_groups', [tables[:3], tables[2:5]], 1, 3),
            ('duplicate_booking', [tables[:3], tables[:3]], 2, 3),
        ]
        results = []
        day = timezone.localdate() + timedelta(days=1)
        for name, selections, success, held in scenarios:
            for attempt in range(1, 4):
                with self.subTest(scenario=name, attempt=attempt):
                    duplicate = name == 'duplicate_booking'
                    request_key = uuid4()
                    count = len(selections)
                    gate = Barrier(count)
                    def submit(index):
                        chosen = selections[index]
                        session, csrf = accounts[0 if duplicate else index]
                        gate.wait(timeout=15)
                        started = perf_counter()
                        try:
                            response = requests.post(
                                self.live_server_url + '/booking/?view=new',
                                cookies={'customer_sessionid': session, 'customer_csrftoken': csrf},
                                data={'date': day.isoformat(), 'time': '18:00', 'duration': '90',
                                      'csrfmiddlewaretoken': csrf,
                                      'name': 'HTTP acceptance', 'phone': '0912345678',
                                      'guests': len(chosen) * 4,
                                      'selected_table': ','.join(str(table.pk) for table in chosen),
                                      'booking_request_key': str(request_key if duplicate else uuid4())},
                                allow_redirects=False, timeout=60,
                            )
                        except requests.exceptions.Timeout:
                            return 'timeout', perf_counter() - started
                        except requests.exceptions.ConnectionError:
                            return 'connection_error', perf_counter() - started
                        outcome = response.status_code
                        if outcome == 302 and '/deposit/' not in response.headers.get('Location', ''):
                            outcome = 'wrong_redirect'
                        if outcome == 200 and 'không còn' not in response.text:
                            outcome = 'unexpected_rejection'
                        return outcome, perf_counter() - started

                    started = perf_counter()
                    with ThreadPoolExecutor(max_workers=count) as pool:
                        responses = list(pool.map(submit, range(count)))
                    elapsed = perf_counter() - started
                    statuses, durations = zip(*responses)
                    durations = sorted(durations)
                    bookings = Booking.objects.filter(date=day)
                    occupied = [pk for booking in bookings.prefetch_related('additional_tables')
                                for pk in booking.table_ids()]
                    results.append({
                        'scenario': name, 'attempt': attempt, 'users': count,
                        'success': statuses.count(302), 'rejected': statuses.count(200),
                        'http_500': statuses.count(500), 'timeouts': statuses.count('timeout'),
                        'connection_errors': statuses.count('connection_error'),
                        'mean_ms': round(mean(durations) * 1000, 2),
                        'p95_ms': round(durations[ceil(count * .95) - 1] * 1000, 2),
                        'max_ms': round(durations[-1] * 1000, 2),
                        'requests_per_second': round(count / elapsed, 2),
                        'held_tables': len(occupied), 'duplicate_tables': len(occupied) - len(set(occupied)),
                    })
                    self.assertEqual(statuses.count(302), success, statuses)
                    self.assertEqual(statuses.count(200), count - success, statuses)
                    self.assertEqual(len(occupied), held)
                    self.assertEqual(len(set(occupied)), held)
                    self.assertEqual(bookings.count(), 1 if duplicate else success)
                    self.assertEqual(BookingDeposit.objects.filter(booking__in=bookings).count(), bookings.count())
                day += timedelta(days=1)
        with Path('artifacts/booking-group-http.csv').open('w', encoding='utf-8', newline='') as output:
            writer = csv.DictWriter(output, fieldnames=results[0])
            writer.writeheader()
            writer.writerows(results)

    @override_settings(BOOKING_DEPOSIT_REQUIRED=False, TABLE_QR_AUTO_CONFIRM=False)
    def test_concurrent_qr_last_portion_and_retry(self):
        from .booking_advanced_service import mark_arrival
        from .booking_service import create_booking
        from .kitchen_service import transition_kitchen_item

        self.initialize()
        RecipeIngredient.objects.create(menu_item=self.menu, ingredient=self.fish, quantity_required=Decimal('.5'))
        other = get_user_model().objects.create_user('qr-acceptance-other')
        Group.objects.get(name='CUSTOMER').user_set.add(other)
        results = []
        for attempt in range(1, 4):
            self.import_stock(Decimal('.5'))
            carts = []
            orders = []
            for index, user in enumerate((self.customer, other)):
                tables = [
                    RestaurantTable.objects.create(area=self.area, code=f'QR-{attempt}-{index}-{n}', capacity=4)
                    for n in range(2)
                ]
                booking = create_booking(user=user, name='QR acceptance', phone='0912345678',
                                         date=timezone.localdate() + timedelta(days=1), time=timezone.localtime().time(),
                                         guests=6, selected_tables=tables)
                now = timezone.now()
                Booking.objects.filter(pk=booking.pk).update(start_time=now - timedelta(minutes=1),
                                                             end_time=now + timedelta(hours=1))
                mark_arrival(booking.pk, actor=self.admin, state='CHECKED_IN', expected_table_id=tables[1].pk)
                orders.append(Order.objects.get(booking=booking))
                client = Client(HTTP_HOST=self.host)
                client.force_login(user)
                client.cookies['customer_sessionid'] = client.cookies[settings.SESSION_COOKIE_NAME].value
                client.get(reverse('table_qr_scan', args=[tables[1].qr_token]))
                client.post(reverse('update_cart', args=[self.menu.pk]), {'quantity': 1})
                page = client.get('/cart/')
                carts.append((client.cookies['customer_sessionid'].value,
                              client.cookies['customer_csrftoken'].value, page.context['qr_checkout']))
            gate = Barrier(2)

            def submit(index):
                session, csrf, checkout = carts[index]
                gate.wait(timeout=10)
                started = perf_counter()
                response = requests.post(
                    self.live_server_url + reverse('table_qr_submit'),
                    cookies={'customer_sessionid': session, 'customer_csrftoken': csrf},
                    data={'csrfmiddlewaretoken': csrf, 'checkout': checkout},
                    allow_redirects=False, timeout=30,
                )
                return response.status_code, response.headers.get('Location'), perf_counter() - started

            started = perf_counter()
            with ThreadPoolExecutor(max_workers=2) as pool:
                responses = list(pool.map(submit, range(2)))
            elapsed = perf_counter() - started
            self.assertCountEqual([row[0] for row in responses], [302, 302])
            accepted = [i for i, row in enumerate(responses) if row[1] != reverse('customer_cart')]
            self.assertEqual(len(accepted), 1)
            winner = accepted[0]
            with ThreadPoolExecutor(max_workers=2) as pool:
                duplicate_responses = list(pool.map(submit, [winner, winner]))
            self.assertEqual([row[:2] for row in duplicate_responses], [responses[winner][:2]] * 2)
            order = orders[winner]
            order_ids = [row.pk for row in orders]
            self.assertEqual(TableOrderSubmission.objects.filter(order_id__in=order_ids).count(), 1)
            line = order.items.get()
            for _ in range(2):
                transition_kitchen_item(order.pk, line.pk, 'READY', actor=self.admin)
            self.fish.refresh_from_db()
            self.assertEqual(self.fish.current_stock, 0)
            self.assertEqual(StockMovement.objects.filter(order_item=line).count(), 1)
            durations = [row[2] for row in responses]
            results.append({
                'attempt': attempt, 'users': 2, 'success': 1, 'rejected': 1, 'http_500': 0,
                'mean_ms': round(mean(durations) * 1000, 2),
                'p95_ms': round(max(durations) * 1000, 2),
                'max_ms': round(max(durations) * 1000, 2),
                'requests_per_second': round(2 / elapsed, 2),
                'stock_movements': 1, 'stock_after': str(self.fish.current_stock),
            })
        with Path('artifacts/booking-group-qr-http.csv').open('w', encoding='utf-8', newline='') as output:
            writer = csv.DictWriter(output, fieldnames=results[0])
            writer.writeheader()
            writer.writerows(results)


@override_settings(BOOKING_DEPOSIT_REQUIRED=True, BOOKING_DEPOSIT_TYPE='FIXED',
                   BOOKING_DEPOSIT_VALUE='200000', SECURE_SSL_REDIRECT=False,
                   CSRF_COOKIE_SECURE=False, SESSION_COOKIE_SECURE=False)
class BookingGroupBrowserAcceptance(BusinessData, StaticLiveServerTestCase):
    host = '127.0.0.1'

    def test_booking_map_and_restock_in_edge(self):
        import asyncio
        import sys
        from playwright.sync_api import sync_playwright

        if sys.platform == 'win32':
            asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
        self.initialize()
        RestaurantTable.objects.bulk_create([
            RestaurantTable(area=self.area, code=f'EDGE-{i:02}', capacity=4) for i in range(1, 20)
        ])
        RecipeIngredient.objects.create(menu_item=self.menu, ingredient=self.fish, quantity_required=Decimal('.5'))
        client = Client()
        client.force_login(self.customer)
        cookie = client.cookies[settings.SESSION_COOKIE_NAME].value
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='msedge', headless=True)
            context = browser.new_context(viewport={'width': 1440, 'height': 1000})
            context.add_cookies([{'name': 'customer_sessionid', 'value': cookie, 'url': self.live_server_url}])
            page = context.new_page()
            page.goto(self.live_server_url + '/booking/?view=new')
            page.locator('#id_date').fill((timezone.localdate() + timedelta(days=1)).isoformat())
            page.locator('#id_time').fill('18:00')
            page.locator('#id_guests').fill('10')
            page.locator('#id_duration').select_option('90')
            buttons = page.locator('.floor-table:enabled')
            buttons.nth(2).wait_for()
            for i in range(3):
                buttons.nth(i).click()
            self.assertEqual(page.locator('.floor-table[aria-pressed=true]').count(), 3)
            self.assertIn('600.000', page.locator('[data-group-deposit]').inner_text())
            self.assertEqual(page.locator('button[form=booking-form][value=confirm]').is_enabled(), True)
            page.screenshot(path='artifacts/booking-group-edge.png', full_page=True)
            page.locator('#id_name').fill('Khach nghiem thu')
            page.locator('#id_phone').fill('0912345678')
            page.locator('button[form=booking-form][value=confirm]').click()
            page.wait_for_url('**/booking/*/deposit/')
            self.assertIn('600.000', page.locator('[data-deposit-page]').inner_text())
            detail_url = self.live_server_url + reverse('customer_food_detail', args=[self.menu.pk])
            page.goto(detail_url)
            self.assertTrue(page.locator('.form-card > .add-form button').is_disabled())
            self.assertIn('Tạm hết món', page.locator('.form-card > .add-form button').inner_text())
            page.screenshot(path='artifacts/booking-group-stock-locked-edge.png', full_page=True)
            browser.close()
        self.import_stock(Decimal('.5'))
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='msedge', headless=True)
            page = browser.new_page()
            page.goto(detail_url)
            self.assertTrue(page.locator('.form-card > .add-form button').is_enabled())
            page.screenshot(path='artifacts/booking-group-stock-restocked-edge.png', full_page=True)
            browser.close()
