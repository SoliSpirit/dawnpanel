// All markup is server-rendered. This preview only reads the local, unsaved form.
(() => {
  const preview = document.querySelector('[data-journal-serp]');
  const form = preview?.closest('form');
  if (!form || !form.elements.namedItem('seo_title')) return;
  const field = name => form.elements.namedItem(name);
  const text = name => (field(name)?.value || '').trim();
  const show = (name, value) => { preview.querySelector(`[data-preview-${name}]`).textContent = value; };
  const n = new Intl.NumberFormat('fa-IR');
  const normalized = value => value.normalize('NFKC').toLowerCase().replace(/[يى]/g,'ی')
    .replace(/ك/g,'ک').replace(/[\s\u200C]+/g,' ').trim();
  function update() {
    const title = text('seo_title') || text('title'), description = text('seo_description') || text('summary');
    const slug = text('slug') || preview.dataset.slug;
    const local = `${preview.dataset.origin}/blog/${slug ? encodeURIComponent(slug)+'/' : ''}`;
    let url = local;
    try {
      const u = new URL(text('seo_canonical'));
      if (u.protocol === 'https:' && !u.username && !u.password && !u.hash) url = u.href;
    } catch { /* An empty or unfinished field uses the article's own URL. */ }
    try { show('url', decodeURI(url)); } catch { show('url', url); }
    show('title', title || 'عنوان مقاله');
    show('description', description || 'توضیح کوتاهی از پاسخ مقاله به خواننده…');
    show('counts', `عنوان: ${n.format([...title].length)} نویسه · توضیح: ${n.format([...description].length)} نویسه`);
    show('visibility', !field('published')?.checked ? 'پیش‌نویس؛ صفحه عمومی نیست.' :
      field('seo_noindex')?.checked ? 'مقاله عمومی است؛ درخواست عدم نمایه‌سازی فعال است.' :
      url !== local ? 'نسخهٔ اصلی در نشانی دیگری است؛ این صفحه در نقشهٔ سایت نمی‌آید.' :
      'مقاله برای نمایه‌سازی باز است و در نقشهٔ سایت می‌آید.');
    const focus = normalized(text('focus_keyword')), hint = preview.querySelector('[data-preview-focus]');
    hint.hidden = !focus;
    if (focus) {
      const places = [[title,'عنوان سئو'],[description,'توضیح متا'],[text('body'),'متن مقاله']]
        .filter(([value]) => normalized(value).includes(focus)).map(([,label]) => label);
      hint.textContent = places.length ? `عبارت اصلی در ${places.join('، ')} دیده می‌شود.` :
        'عبارت اصلی عیناً در عنوان، توضیح یا متن دیده نمی‌شود. خوانایی را به تکرار عبارت ترجیح بدهید.';
    }
  }
  form.addEventListener('input', update);
  form.addEventListener('change', update);
  update();
})();
