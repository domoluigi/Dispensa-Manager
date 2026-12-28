// Tocchi rapidi e messaggi di esito: node tests/test_quantita.js
// Esegue le funzioni vere di app.js con un server finto che risponde in ritardo.
const fs = require('fs');
const path = require('path');
const js = fs.readFileSync(path.join(__dirname, '..', 'dispensa_manager', 'www', 'app.js'), 'utf8').replace(/\r\n/g, '\n');

let ok = 0, tot = 0;
function verifica(nome, vero) { tot++; if (vero) ok++; console.log((vero ? 'OK  ' : 'FAIL') + ' | ' + nome); }
function pezzo(inizio, fine) {
  const i = js.indexOf(inizio), j = js.indexOf(fine, i);
  if (i < 0 || j < 0) throw new Error('non trovato in app.js: ' + inizio);
  return js.slice(i, j);
}
const codice = pezzo('async function esitoOk(', 'function apriModifica(') + pezzo('async function salvaModifica(', '// Dark mode')
  + pezzo('async function eliminaProdotto(', 'function avviaFotoScan(');

function banco(rifiuta = false) {
  const s = { quantita: 5, messaggi: [], schermate: [], annulla: null, chiamate: 0 };
  const prodottiCache = [{ id: 1, quantita: 5 }];
  const apiFetch = async (url, opts) => {
    const n = ++s.chiamate;
    await new Promise(r => setTimeout(r, n % 2 ? 15 : 2));        // le risposte non arrivano nell'ordine di partenza
    if (rifiuta) return { ok: false, status: 400, json: async () => ({ error: 'no' }) };
    const corpo = opts.body ? JSON.parse(opts.body) : {};
    const prima = s.quantita;
    if ('delta' in corpo) s.quantita = Math.max(0, prima + corpo.delta);
    return { ok: true, status: 200, json: async () => ({ ok: true, quantita: s.quantita, variazione: s.quantita - prima }) };
  };
  const documento = { getElementById: () => ({ value: 'x' }) };
  const f = new Function('apiFetch', 'API_BASE', 'prodottiCache', 'applicaFiltroSort', 'toast', 'toastUndo', 'showScreen', 'document',
    'confirm', 'modProdottoId', 'modQtyCorrente', codice + '; return { consumaRapido, aggiungiRapido, salvaModifica, eliminaProdotto };')(
    apiFetch, () => '', prodottiCache, () => {}, m => s.messaggi.push(m), (m, fn) => { s.messaggi.push(m); s.annulla = fn; },
    x => s.schermate.push(x), documento, () => true, 1, 5);
  return { s, f, prodottiCache };
}

(async () => {
  let b = banco();
  await Promise.all([1, 2, 3, 4].map(() => b.f.aggiungiRapido(1)));
  verifica('quattro + rapidi: da 5 a 9', b.s.quantita === 9 && b.prodottiCache[0].quantita === 9);
  await b.s.annulla();
  verifica("Annulla toglie solo l'ultimo tocco", b.s.quantita === 8 && b.prodottiCache[0].quantita === 8);

  b = banco();
  await Promise.all(Array.from({ length: 7 }, () => b.f.consumaRapido(1)));
  verifica('sette − partendo da 5: zero, e solo cinque messaggi', b.s.quantita === 0 && b.s.messaggi.length === 5);
  await b.s.annulla();
  verifica('Annulla dopo lo zero rimette un pezzo', b.s.quantita === 1);

  b = banco(true);
  await b.f.aggiungiRapido(1);
  verifica('+ rifiutato dal server: errore e quantità invariata', /non aggiornata/.test(b.s.messaggi[0]) && b.prodottiCache[0].quantita === 5);
  await b.f.salvaModifica();
  verifica('modifica rifiutata: niente «Prodotto aggiornato!»', !b.s.messaggi.includes('Prodotto aggiornato!') && /Errore/.test(b.s.messaggi[1]));
  await b.f.eliminaProdotto(1);
  verifica('eliminazione rifiutata: niente «Prodotto eliminato»', /non eliminato/.test(b.s.messaggi[2]));
  verifica('dopo un rifiuto si resta sulla schermata', b.s.schermate.length === 0);

  b = banco();
  await b.f.salvaModifica();
  verifica('modifica accettata: messaggio e ritorno all\'inventario', b.s.messaggi[0] === 'Prodotto aggiornato!' && b.s.schermate[0] === 'screen-inventario');

  verifica('nessuna quantità assoluta calcolata dalla schermata', !/quantita: (nuova|nuovaQty|qtyAttuali)/.test(js));
  console.log(ok + '/' + tot);
  process.exit(ok === tot ? 0 : 1);
})();
