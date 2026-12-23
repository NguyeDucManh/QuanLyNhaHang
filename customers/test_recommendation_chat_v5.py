from unittest.mock import patch

from django.test import Client, TestCase
from django.urls import reverse

from .models import Ingredient, MenuItem, RecipeIngredient
from .test_business import BusinessData


class RecommendationChatTests(BusinessData, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.initialize()
        MenuItem.objects.exclude(pk__in=[cls.menu.pk, cls.second.pk]).update(is_available=False)
        chili = Ingredient.objects.create(name='Tương ớt', code='QA-CHILI', unit='kg')
        shrimp = Ingredient.objects.create(name='Tôm', code='QA-SHRIMP', unit='kg')
        octopus = Ingredient.objects.create(name='Bạch tuộc', code='QA-OCTOPUS', unit='kg')
        from django.utils import timezone
        from uuid import uuid4
        from .inventory_service import create_document, confirm_document
        receipt = create_document(actor=cls.admin, kind='receipt', date=timezone.localdate(),
                                  supplier=cls.supplier, request_key=uuid4(),
                                  items=[{'ingredient': item, 'quantity': 2} for item in (chili, shrimp, octopus)])
        confirm_document(receipt.pk, kind='receipt', actor=cls.admin)
        cls.menu.name, cls.menu.price = 'Bạch tuộc sốt cay kiểm thử', 380000
        cls.second.name, cls.second.price = 'Tôm rang sốt cay kiểm thử', 395000
        for item in (cls.menu, cls.second):
            item.save()
            RecipeIngredient.objects.create(menu_item=item, ingredient=chili, quantity_required='0.010')
        RecipeIngredient.objects.create(menu_item=cls.second, ingredient=shrimp, quantity_required='0.100')
        RecipeIngredient.objects.create(menu_item=cls.menu, ingredient=octopus, quantity_required='0.100')

    def ask(self, client, question):
        response = client.post(reverse('ai_chat_message'), {'message': question}, content_type='application/json')
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_preferences_survive_five_turns_and_remain_session_private(self):
        client = Client()
        first, budget, seafood, excludes, more = [self.ask(client, question) for question in (
            'Tôi muốn ăn cay', 'dưới 500k', 'hải sản', 'không ăn tôm', 'còn món khác không',
        )]
        self.assertIn(self.second.pk, first['menu_ids'])
        self.assertEqual(budget['menu_ids'], [self.menu.pk])
        self.assertEqual(seafood['menu_ids'], [self.menu.pk])
        self.assertLessEqual(float(budget['plan_total']), 500000)
        self.assertEqual(excludes['menu_ids'], [self.menu.pk])
        self.assertEqual(excludes['dishes'][0]['url'], reverse('customer_food_detail', args=[self.menu.pk]))
        self.assertEqual(more['menu_ids'], [])
        self.assertIn('dưới 500.000', more['answer'])
        self.assertIn('loại tôm', more['answer'])
        self.assertTrue(client.get(reverse('ai_chat_history')).json()['messages'][0]['dishes'])
        self.assertEqual(Client().get(reverse('ai_chat_history')).json()['messages'], [])

    def test_budget_reply_formats_validation_topic_and_private_sessions(self):
        from .ai.chatbot.answer_guard import OUT_OF_SCOPE
        from .ai.chatbot.normalization import budget_reply

        for text in ('100000', '100.000', '100,000', '100.000 đồng', '100k',
                     '100 nghìn', '100 ngàn', '100000 VND'):
            with self.subTest(text=text):
                self.assertEqual(budget_reply(text), 100000)
        for text, expected in [('1 triệu', 1000000), ('1tr', 1000000), ('1,5 triệu', 1500000)]:
            self.assertEqual(budget_reply(text), expected)
        for text in ('0', '-100k', '1000abc', '1,2.3k'):
            self.assertIsNone(budget_reply(text))

        client, other = Client(), Client()
        self.assertIn('bao nhiêu', self.ask(client, 'Gợi ý theo ngân sách')['answer'])
        self.assertIn('chưa hợp lệ', self.ask(client, '-100k')['answer'])
        low = self.ask(client, '100000')
        self.assertEqual(low['entities']['max_price'], 100000)
        self.assertEqual(low['menu_ids'], [])
        self.assertEqual(self.ask(other, '100k')['intent'], 'UNKNOWN')
        self.assertEqual(self.ask(client, '100.000 đồng')['entities']['max_price'], 100000)
        self.assertEqual(self.ask(client, '100k')['entities']['max_price'], 100000)
        updated = self.ask(client, 'Đổi ngân sách thành 1 triệu')
        self.assertEqual(updated['entities']['max_price'], 1000000)
        self.assertEqual(updated['quantities'], {str(self.menu.pk): 1, str(self.second.pk): 1})
        self.assertEqual(float(updated['plan_total']), 775000)
        self.assertEqual(self.ask(client, 'Ai phát minh ra kính viễn vọng?')['answer'], OUT_OF_SCOPE)
        booking = self.ask(client, 'Đặt bàn')
        self.assertEqual(booking['intent'], 'BOOKING_AVAILABILITY')
        self.assertIn('bao nhiêu người', booking['answer'])
        self.assertEqual(self.ask(client, 'Nhà hàng mở cửa lúc mấy giờ?')['intent'], 'OPENING_HOURS')

    def test_retry_returns_saved_result_without_duplicate_message(self):
        from uuid import uuid4

        client = Client()
        client.get(reverse('ai_chat_history'))
        url = reverse('ai_chat_message')
        body = {'message': 'Gợi ý theo ngân sách', 'request_id': str(uuid4())}
        first = client.post(url, body, content_type='application/json')
        second = client.post(url, body, content_type='application/json')
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json(), second.json())
        self.assertEqual(len(client.get(reverse('ai_chat_history')).json()['messages']), 1)
        mismatch = client.post(url, {**body, 'message': '100k'}, content_type='application/json')
        self.assertEqual(mismatch.status_code, 409)

    def test_unknown_and_unavailable_model_reply_without_private_data(self):
        client = Client()
        with patch('customers.ai.chatbot.rag_service.retrieve', side_effect=RuntimeError('internal details')):
            unknown = self.ask(client, 'zzzvuo')
            fallback = self.ask(client, 'Hướng dẫn nhắn nhân viên')
        self.assertEqual(unknown['tool'], 'clarification')
        self.assertEqual(fallback['tool'], 'policy_fallback')
        self.assertNotIn('internal details', fallback['answer'])

    def test_recommendation_page_uses_verified_ingredient_and_budget(self):
        response = self.client.get(reverse('customer_recommendations'), {'flavor':'cay','q':'bạch tuộc','budget':400000})
        self.assertContains(response, self.menu.name)
        self.assertNotContains(response, self.second.name)
