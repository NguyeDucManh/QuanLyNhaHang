from django.urls import path
from .table_service_requests import ServiceUpdates
from .consumers import ManagementUpdatesConsumer,FinancialUpdatesConsumer,ChatUpdatesConsumer,InventoryUpdatesConsumer,ControlCenterUpdatesConsumer,OrdersUpdatesConsumer

websocket_urlpatterns = [
    path('ws/customer/table-service/', ServiceUpdates.as_asgi()),
    path('ws/management/control/',ControlCenterUpdatesConsumer.as_asgi()),
    path('ws/management/inventory/',InventoryUpdatesConsumer.as_asgi(),{'stream':'inventory'}),
    path('ws/chat/<int:conversation_id>/',ChatUpdatesConsumer.as_asgi()),
    path('ws/management/payments/',FinancialUpdatesConsumer.as_asgi(),{'stream':'payments'}),
    path('ws/management/invoices/<int:invoice_id>/',FinancialUpdatesConsumer.as_asgi(),{'stream':'invoice'}),
    path('ws/customer/invoices/<int:invoice_id>/',FinancialUpdatesConsumer.as_asgi(),{'stream':'customer_invoice'}),
    path('ws/management/kitchen/', ManagementUpdatesConsumer.as_asgi(), {'stream':'kitchen'}),
    path('ws/management/orders/', OrdersUpdatesConsumer.as_asgi(), {'stream':'orders'}),
    path('ws/management/orders/<int:order_id>/', ManagementUpdatesConsumer.as_asgi(), {'stream':'order'}),
]
