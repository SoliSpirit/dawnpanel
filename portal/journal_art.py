"""Local editorial covers and their Persian descriptions, shared by the desk and the magazine."""
COVERS={
    'google-flow':('گوگل فلو','قاب‌های پیاپی فیلم روی یک کرهٔ کاغذی، با منظرهٔ مشترک غروب'),
    'google-ai-pro':('گوگل AI Pro','یک منشور ستاره‌ای میان میز کار تکی و چند میز کنار هم'),
    'soundcloud':('ساندکلاد','موج صدای نارنجی که از میکروفون به ابری کاغذی می‌رسد'),
    'spotify':('اسپاتیفای','هدفون سبز دور مجموعه‌ای از جلدهای آلبوم'),
    'youtube':('یوتیوب','یک سینمای مینیاتوری در چمدان باز، با پرده و حلقهٔ فیلم'),
    'telegram':('تلگرام','هواپیمای کاغذی آبی بالای حباب‌های گفتگو و پاکت‌های پیام'),
}
COVER_CHOICES=[('', 'تصویر پیش‌فرض مجله'),*((key,label) for key,(label,_) in COVERS.items())]


def cover_asset(key,*,small=False):
    if key in COVERS:
        return f'artwork/journal/{key}{"-480" if small else ""}.webp'
