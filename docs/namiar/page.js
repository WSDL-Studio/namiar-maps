// The page that shows a received namiar. Everything after the # comes from whoever sent the link: never treat it as HTML.
(function () {
  // The compact form (2~lat,lon~ele~gps~time36~place~name~trail) or the older one with field names (v=1&la=…).
  var q = {}, h = location.hash.replace(/^#/, '');
  if (h.indexOf('2~') === 0) {
    var f = h.split('~').map(function (x) { try { return decodeURIComponent(x.replace(/\+/g, ' ')); } catch (e) { return x; } });
    var ll = (f[1] || '').split(',');
    q = { la: ll[0], lo: ll[1], e: f[2], a: f[3], t: f[4] ? String(parseInt(f[4], 36)) : '', p: f[5], f: f[6], r: f[7], l: f[8] || '' };
  } else {
    h.split('&').forEach(function (kv) {
      var i = kv.indexOf('='); if (i > 0) q[kv.slice(0, i)] = decodeURIComponent(kv.slice(i + 1).replace(/\+/g, ' '));
    });
  }
  var lat = parseFloat(q.la), lon = parseFloat(q.lo);
  if (!(lat >= -90 && lat <= 90 && lon >= -180 && lon <= 180)) { document.getElementById('place').textContent = 'Niepełny link'; return; }
  var t = parseInt(q.t || '0', 10), age = t ? Math.max(0, Math.round((Date.now() / 1000 - t) / 60)) : null;
  // The Polish genitive of a first name: the same rules in the same order as NamiarCode.genitive in the app
  // (core/share/NamiarCode.kt). Shared vectors: tools/tests/namiar-vectors.json. Change a rule on both sides.
  function gen(name) {
    var n = name.trim();
    if (n.length < 3) return n;
    var l = n.toLowerCase();
    if (/ia$/.test(l)) return n.slice(0, -1);              // Ania → Ani, Kasia → Kasi
    if (/ja$/.test(l)) return n.slice(0, -2) + 'i';        // Maja → Mai
    if (/(ka|ga)$/.test(l)) return n.slice(0, -1) + 'i';   // Monika → Moniki, Olga → Olgi
    if (/a$/.test(l)) return n.slice(0, -1) + 'y';         // Marta → Marty
    if (/ek$/.test(l)) return n.slice(0, -2) + 'ka';       // Marek → Marka
    if (/eł$/.test(l)) return n.slice(0, -2) + 'ła';       // Paweł → Pawła
    if (/o$/.test(l)) return n;                            // Bruno, Hugo: no certain form
    if (/[bcdfghjklmnprstwz]$/.test(l)) return n + 'a';    // Piotr → Piotra, Adam → Adama
    return n;
  }
  // Text from the link. Leaflet reads a string label as HTML, so labels get a text node.
  var MAX_NAME = 80;
  function clip(text) { text = String(text || ''); return text.length > MAX_NAME ? text.slice(0, MAX_NAME) + '…' : text; }
  function label(text) { return document.createTextNode(clip(text)); }
  document.getElementById('icon').addEventListener('error', function () { this.style.visibility = 'hidden'; });
  document.getElementById('from').textContent = q.f ? 'Namiar od ' + gen(clip(q.f)) : 'Namiar';
  document.getElementById('place').textContent = clip(q.p) || 'Pozycja';
  var meta = [];
  if (q.e) meta.push(clip(q.e) + ' m');
  if (age !== null) meta.push(age < 1 ? 'przed chwilą' : age < 60 ? age + ' min temu' : Math.floor(age / 60) + ' h ' + (age % 60) + ' min temu');
  if (q.a) meta.push('GPS ±' + clip(q.a) + ' m');
  document.getElementById('meta').textContent = meta.join(' · ');
  if (age !== null && age >= 240) document.getElementById('stale').hidden = false;
  document.getElementById('pos').textContent = lat.toFixed(5) + '\n' + lon.toFixed(5);
  // Opening in the app. A browser does not tell whether Namiar is installed. In Chrome on Android an intent:// address
  // opens the app, or without it returns to the fallback address (this page with ?noapp=1), where we offer to install.
  // Tried once, by itself, right after the link is opened.
  var payload = location.hash.replace(/^#/, '');
  var android = /Android/i.test(navigator.userAgent), chrome = /Chrome\//i.test(navigator.userAgent) && !/EdgA|OPR|SamsungBrowser/i.test(navigator.userAgent);
  var noapp = /[?&]noapp=1/.test(location.search);
  var fallback = location.origin + location.pathname + '?noapp=1' + location.hash;
  var intentUrl = 'intent://n?' + payload + '#Intent;scheme=namiar;package=pl.mudnav.app;S.browser_fallback_url=' + encodeURIComponent(fallback) + ';end';
  var openBtn = document.getElementById('open');
  openBtn.href = android && chrome ? intentUrl : 'namiar://n?' + payload;
  if (noapp) { document.getElementById('noapp').hidden = false; }
  else if (android && chrome && payload && !sessionStorage.getItem('namiar-tried-' + payload)) {
    sessionStorage.setItem('namiar-tried-' + payload, '1');
    setTimeout(function () { location.href = intentUrl; }, 300);
  }
  document.getElementById('osm').href = 'https://www.openstreetmap.org/?mlat=' + lat + '&mlon=' + lon + '#map=15/' + lat + '/' + lon;
  var map = L.map('map', { zoomControl: false }).setView([lat, lon], 14);
  L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', { maxZoom: 18, attribution: '© OpenStreetMap' }).addTo(map);
  var here = L.circleMarker([lat, lon], { radius: 9, color: '#1E2212', weight: 2, fillColor: '#FC8C04', fillOpacity: 1 }).addTo(map);
  here.bindTooltip(label(q.p || 'Nadawca'), { permanent: true, direction: 'top', offset: [0, -10] }).openTooltip();
  // The course of the trail (field 8, like Google's encoded polyline with the alphabet A-Za-z0-9.-) is a solid line.
  // Older links have only the points A, B, C, joined by a dashed one.
  function decodeLine(str) {
    var out = [], i = 0, la = 0, lo = 0;
    var AL = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789.-';
    function next() { var r = 0, sh = 0, b; do { if (i >= str.length) return null; b = AL.indexOf(str.charAt(i++)); if (b < 0) return null; r |= (b & 0x1f) << sh; sh += 5; } while (b >= 0x20); return (r & 1) ? ~(r >> 1) : (r >> 1); }
    while (i < str.length) { var da = next(), db = next(); if (da === null || db === null) break; la += da; lo += db; out.push([la / 1e5, lo / 1e5]); }
    return out;
  }
  var routeAll = [];
  if (q.r) {
    var pts = q.r.split(';').map(function (s) { var f = s.split(','); return [parseFloat(f[0]), parseFloat(f[1]), f[2] || '']; })
      .filter(function (p) { return isFinite(p[0]) && isFinite(p[1]); });
    var line = q.l ? decodeLine(q.l) : [];
    if (line.length >= 2) L.polyline(line, { color: '#FC8C04', weight: 5, opacity: 0.95 }).addTo(map);
    else if (pts.length >= 2) L.polyline(pts.map(function (p) { return [p[0], p[1]]; }), { color: '#FC8C04', weight: 4, dashArray: '8 6' }).addTo(map);
    pts.forEach(function (p, i) {
      L.circleMarker([p[0], p[1]], { radius: 7, color: '#1E2212', weight: 2, fillColor: '#2F5D3A', fillOpacity: 1 }).addTo(map)
        .bindTooltip(label(String.fromCharCode(65 + i) + (p[2] ? ' · ' + p[2] : '')), { direction: 'top', offset: [0, -8] });
    });
    routeAll = (line.length >= 2 ? line : pts.map(function (p) { return [p[0], p[1]]; }));
    if (routeAll.length >= 2) map.fitBounds(L.latLngBounds(routeAll).extend([lat, lon]), { padding: [30, 30] });
  }
  if (navigator.geolocation) navigator.geolocation.getCurrentPosition(function (p) {
    var a = p.coords.latitude * Math.PI / 180, b = lat * Math.PI / 180, dl = (lon - p.coords.longitude) * Math.PI / 180;
    var d = Math.acos(Math.min(1, Math.sin(a) * Math.sin(b) + Math.cos(a) * Math.cos(b) * Math.cos(dl))) * 6371000;
    var y = Math.sin(dl) * Math.cos(b), x = Math.cos(a) * Math.sin(b) - Math.sin(a) * Math.cos(b) * Math.cos(dl);
    var brg = (Math.atan2(y, x) * 180 / Math.PI + 360) % 360;
    document.getElementById('dist').textContent = d < 1000 ? Math.round(d / 10) * 10 + ' m' : (d / 1000).toFixed(1).replace('.', ',') + ' km';
    document.getElementById('bear').textContent = Math.round(brg) + '°';
    L.circleMarker([p.coords.latitude, p.coords.longitude], { radius: 6, color: '#fff', weight: 2, fillColor: '#2F5D3A', fillOpacity: 1 }).addTo(map)
      .bindTooltip('Ty (Twój telefon)', { permanent: true, direction: 'bottom', offset: [0, 8] }).openTooltip();
    // The view holds the sender, this phone and the whole trail.
    map.fitBounds(L.latLngBounds([[lat, lon], [p.coords.latitude, p.coords.longitude]].concat(routeAll)), { padding: [40, 40] });
  }, function () {}, { timeout: 8000 });
})();
