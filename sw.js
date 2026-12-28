// מאפשר לפתוח את האתר גם בלי קליטה.
// תמיד קודם הרשת, ורק אם היא לא עונה תוך 4 שניות: העותק האחרון ששמור בטלפון.
// לכן גרסה חדשה מגיעה מיד, ואי אפשר להיתקע על גרסה ישנה.
//
// ביטול: להעלות במקום הקובץ הזה את sw-off.js בשם sw.js.
const CACHE = 'blatner-1'

self.addEventListener('install', () => self.skipWaiting())
self.addEventListener('activate', e => e.waitUntil((async () => {
  for (const k of await caches.keys()) if (k.startsWith('blatner-') && k !== CACHE) await caches.delete(k)
  await self.clients.claim()
})()))

self.addEventListener('fetch', e => {
  // רק הדף עצמו. הנתונים והתמונות מהשרת לא עוברים כאן.
  if (e.request.mode !== 'navigate' || e.request.method !== 'GET') return
  const home = self.registration.scope
  const url = new URL(e.request.url)
  const isHome = url.origin + url.pathname === home || url.origin + url.pathname === home + 'index.html'
  if (!isHome) return
  // שמירה שנכשלת (אין מקום בטלפון) לעולם לא פוגעת במה שמוצג
  const net = fetch(e.request).then(r => {
    if (r.ok && (r.headers.get('content-type') || '').includes('html')) {
      const copy = r.clone()
      e.waitUntil(caches.open(CACHE).then(c => c.put(home, copy)).catch(() => { }))
    }
    return r
  })
  e.waitUntil(net.catch(() => { }))   // גם אם כבר הצגנו את העותק השמור, מסיימים לשמור את החדש
  const stored = () => caches.match(home, { cacheName: CACHE }).catch(() => null)
  e.respondWith((async () => {
    const slow = new Promise(res => setTimeout(res, 4000))
    const first = await Promise.race([net.catch(() => null), slow])
    if (first && first.ok) return first
    return (await stored()) || net
  })())
})
