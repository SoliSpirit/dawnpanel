from django.contrib import admin
from django.urls import path,re_path
from django.shortcuts import redirect
from portal import views as v
from portal import chat
from portal import crypto_topups
urlpatterns=[path('support/chat/',chat.customer_chat,name='customer_chat'),path('staff/chat/',chat.chat_desk,name='chat_desk'),path('staff/chat/api/',chat.support_list,name='chat_support_list'),path('staff/chat/api/<uuid:pk>/',chat.support_thread,name='chat_support_thread'),path('',v.home,name='home'),path('ai/',v.ai_catalog,name='ai_catalog'),path('contact/',v.contact,name='contact'),path('services/',v.catalog,name='catalog'),path('services/<int:pk>/',v.product,name='product'),path('login/',v.sign_in,name='login'),path('login/verify/',v.verify,name='verify'),path('logout/',v.sign_out,name='logout'),path('account/',v.dashboard,name='dashboard'),path('account/profile/',v.profile,name='profile'),path('account/gift/',v.gift,name='gift'),path('account/referrals/',v.referrals,name='referrals'),path('account/orders/',v.orders,name='orders'),path('account/orders/<int:pk>/',v.order_detail,name='order'),path('account/checkout/',v.checkout,name='checkout'),path('account/charge/',v.charge,name='charge'),path('account/tickets/',v.tickets,name='tickets'),path('account/tickets/<int:pk>/',v.ticket_detail,name='ticket'),path('account/tickets/<int:pk>/close/',v.close_ticket,name='close_ticket'),path('payment/verify/',v.payment_callback,name='payment'),path('payment/verify',v.payment_callback),path('staff/',v.staff,name='staff'),path('staff/order/<int:pk>/',v.staff_order,name='staff_order'),path('admin/',admin.site.urls),path('blog/',v.blog,name='blog'),path('blog/<str:slug>/',v.post,name='post'),path('robots.txt',v.robots),path('sitemap.xml',v.sitemap),path('healthz/',v.health),path('<str:page>/',v.legal,name='legal')]

from django.conf import settings
from django.conf.urls.static import static
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
urlpatterns.insert(0,path('go/<slug:code>/',v.campaign,name='campaign'))
urlpatterns.insert(0,path('login/register/',v.register,name='register'))
urlpatterns.insert(0,re_path(r'^rates/?$',v.removed_page))
urlpatterns.insert(0,path('services/category/<slug:section_key>/',v.catalog_section,name='catalog_section'))
urlpatterns.insert(0,path('services/plans/<int:pk>/',v.family_plans,name='family_plans'))
urlpatterns[:0]=[path('account/charge/crypto/',crypto_topups.crypto_request,name='crypto_request'),
                  path('staff/ticket/<int:pk>/settle-crypto/',crypto_topups.settle_view,name='settle_crypto')]
from django.views.generic import TemplateView
urlpatterns.insert(0,path('product-cover/<int:pk>.jpg',v.product_cover,name='product_cover'))
urlpatterns[:0]=[path('services/<int:pk>/<str:slug>/',v.product,name='product_named'),path('faq/',TemplateView.as_view(template_name='faq.html',extra_context={'title':'سوالات متداول دان‌پنل','description':'راهنمای ثبت سفارش، انتخاب اشتراک، پیگیری خرید و شارژ کیف پول دان‌پنل.'}),name='faq')]
