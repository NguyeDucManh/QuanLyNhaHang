from django.core.management.base import BaseCommand,CommandError
from django.conf import settings
from django.urls import reverse
import stripe
from customers.stripe_configuration import configuration_errors, valid_return_origin


class Command(BaseCommand):
    help='Check Stripe Test Checkout configuration without printing secrets or changing data.'
    def add_arguments(self,parser):
        parser.add_argument('--probe-read',action='store_true',help='Read one Checkout Session from Stripe; does not create or pay anything.')
    def handle(self,*args,**options):
        self.stdout.write('Stripe SDK: '+stripe.VERSION)
        self.stdout.write('Hosted Checkout: STRIPE_PUBLISHABLE_KEY is optional.')
        if valid_return_origin(settings.STRIPE_PUBLIC_BASE_URL):
            self.stdout.write('Configured public webhook URL: '+settings.STRIPE_PUBLIC_BASE_URL+reverse('stripe_webhook'))
        if not settings.ON_RENDER:
            self.stdout.write('Local Stripe CLI forward target: http://127.0.0.1:8000'+reverse('stripe_webhook'))
        errors=configuration_errors()
        if errors:
            for error in errors:self.stderr.write(error)
            raise CommandError('Stripe configuration is incomplete; no API call was made.')
        self.stdout.write(self.style.SUCCESS('Configuration format OK. API credentials and webhook delivery still require a real Test Mode checkout.'))
        if options['probe_read']:
            from customers.deposit_service import stripe_client
            from customers.deposit_views import log_checkout_error
            try:
                stripe_client().v1.checkout.sessions.list({'limit':1})
            except stripe.StripeError as error:
                log_checkout_error(error,'config_probe')
                raise CommandError('Stripe read probe failed; see sanitized diagnostic. Read access does not establish create access.') from None
            self.stdout.write(self.style.SUCCESS('Stripe Checkout read probe OK. Create permission and webhook delivery remain unverified.'))
