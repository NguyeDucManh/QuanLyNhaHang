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
        self.assertIn(self.second.pk, budget['menu_ids'])
        self.assertIn(self.second.pk, seafood['menu_ids'])
        self.assertEqual(excludes['menu_ids'], [self.menu.pk])
        self.assertEqual(excludes['dishes'][0]['url'], reverse('customer_food_detail', args=[self.menu.pk]))
        self.assertEqual(more['menu_ids'], [])
        self.assertIn('dưới 500.000', more['answer'])
        self.assertIn('loại tôm', more['answer'])
        self.assertTrue(client.get(reverse('ai_chat_history')).json()['messages'][0]['dishes'])
        self.assertEqual(Client().get(reverse('ai_chat_history')).json()['messages'], [])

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
