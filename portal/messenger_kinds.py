"""Public order types. These keys are URL filters, not legacy bot category IDs."""
KINDS = {
    'channel-members': 'ممبر کانال',
    'group-members': 'ممبر گروه',
    'post-views': 'بازدید پست',
    'reactions': 'واکنش (ری‌اکشن)',
    'rubino-followers': 'فالوور روبینو',
    'rubino-likes': 'لایک پست روبینو',
    'rubino-views': 'بازدید پیج روبینو',
    'story-views': 'بازدید استوری',
    'other-members': 'سایر خدمات ممبر',
    'other-views': 'سایر خدمات بازدید',
    'other-services': 'سایر خدمات',
}
KIND_ORDER = {key:index for index,key in enumerate(KINDS)}


def order_kind(platform, title):
    """Classify a normalized product title; don't infer a destination from an
    emoji, a shared target prompt or a mention in buying instructions."""
    words=set(title.split())
    phrase=f' {title} '
    rubino=platform=='rubika' and 'روبینو' in words
    kinds=set()
    if words & {'ممبر','عضو','اعضا','اعضای'}:
        destination=words & {'کانال','گروه'}
        kinds.add('channel-members' if destination=={'کانال'} else
                  'group-members' if destination=={'گروه'} else 'other-members')
    if words & {'بازدید','ویو'}:
        if 'استوری' in words:kinds.add('story-views')
        elif 'پست' in words:kinds.add('post-views')
        elif rubino and words & {'پیج','صفحه'}:kinds.add('rubino-views')
        else:kinds.add('other-views')
    if words & {'واکنش','ریاکشن'} or ' ری اکشن ' in phrase:
        kinds.add('reactions')
    if words & {'فالوور','فالور','دنبالکننده'} or ' دنبال کننده ' in phrase:
        kinds.add('rubino-followers' if rubino else 'other-services')
    if 'لایک' in words:kinds.add('rubino-likes' if rubino else 'other-services')
    # A new or mixed service remains browsable without making a false promise.
    return kinds.pop() if len(kinds)==1 else 'other-services'
