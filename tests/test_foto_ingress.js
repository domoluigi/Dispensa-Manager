// Indirizzi delle foto dal menu di Home Assistant (Ingress) e fuori: node tests/test_foto_ingress.js
const fs = require('fs');
const path = require('path');
const js = fs.readFileSync(path.join(__dirname, '..', 'dispensa_manager', 'www', 'app.js'), 'utf8').replace(/\r\n/g, '\n');

let ok = 0, tot = 0;
function verifica(nome, vero) { tot++; if (vero) ok++; console.log((vero ? 'OK  ' : 'FAIL') + ' | ' + nome); }

// le funzioni vere di app.js, dall'inizio del file alla gestione degli accessi
const testa = js.slice(0, js.indexOf('function getAccessToken('));
function app(pathname, cfUrl = '') {
  return new Function('window', 'document', testa + '; return { safeUrl, urlFoto: typeof urlFoto === "function" ? urlFoto : (u => u) };')(
    { location: { pathname } }, { querySelector: () => ({ content: cfUrl }) });
}
const FOTO = '/dispensa-images/12-0a1b2c3d.jpg';

const ha = app('/api/hassio_ingress/AbC_123/');
verifica('dal menu HA: dettaglio sotto Ingress', ha.safeUrl(FOTO) === '/api/hassio_ingress/AbC_123' + FOTO);
verifica('dal menu HA: conferma sotto Ingress', ha.urlFoto(FOTO) === '/api/hassio_ingress/AbC_123' + FOTO);
verifica('dal menu HA: foto di Open Food Facts invariata', ha.safeUrl('https://images.example/a.jpg') === 'https://images.example/a.jpg');
verifica('dal menu HA: niente javascript: o data:', ha.safeUrl('javascript:alert(1)') === '' && ha.safeUrl('data:text/html,x') === '');

const lan = app('/');
verifica('in casa o dal telefono: indirizzo invariato', lan.safeUrl(FOTO) === FOTO && lan.urlFoto(FOTO) === FOTO);
verifica('dal dominio esterno: stesso dominio', app('/', 'https://dispensa.example').safeUrl(FOTO) === 'https://dispensa.example' + FOTO);
verifica('nessuna foto: vuoto', ha.safeUrl(null) === '' && ha.urlFoto(undefined) === '');

verifica('nessun punto usa immagine_url senza passare di qui', !/\.src\s*=\s*[\w.]*immagine_url/.test(js) && !/src="' \+ p\.immagine_url/.test(js));
console.log(ok + '/' + tot);
process.exit(ok === tot ? 0 : 1);
