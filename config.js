// Adres serwera API używany przez index.html, indexadv.html i wykresy.html.
// Na stronie www zostaje pusty: strony i API są na tym samym serwerze.
// W aplikacji mobilnej (Capacitor) skrypt `npm run sync:demo` w folderze mobile/ zapisuje
// własny www/config.js z adresem serwera, np. window.API_BASE = "https://twoj-serwer.onrender.com";
window.API_BASE = window.API_BASE || "";
