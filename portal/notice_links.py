"""Links opened outside the staff session (Telegram clients and mail readers)."""
from django.urls import reverse


def staff_link(route='admin:index',args=None,*,query=None,fragment=None):
    path=reverse(route,args=args,query=query,fragment=fragment)
    return 'https://dawnpanel.ir'+reverse('login',query={'next':path})
