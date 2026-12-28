// Tasto Indietro: node tests/test_indietro.js
// Esegue il codice vero di app.js con una cronologia finta che, come quella del browser, risponde in ritardo.
const fs = require('fs');
const path = require('path');
const js = fs.readFileSync(path.join(__dirname, '..', 'dispensa_manager', 'www', 'app.js'), 'utf8').replace(/\r\n/g, '\n');

let ok = 0, tot = 0;
function verifica(nome, vero) { tot++; if (vero) ok++; console.log((vero ? 'OK  ' : 'FAIL') + ' | ' + nome); }
const inizio = js.indexOf("const HOME = 'screen-inventario'"), fine = js.indexOf('// Finestre e selezione multipla', inizio);
if (inizio < 0 || fine < 0) { console.log('FAIL | gestione della cronologia assente in app.js'); process.exit(1); }
const attesa = (ms = 15) => new Promise(r => setTimeout(r, ms));

function banco(statoIniziale = [null]) {
  const s = { voci: [...statoIniziale], i: statoIniziale.length - 1, uscito: false, schermata: 'screen-inventario', aperte: [], ocr: 'none', alPop: null };
  const history = {
    get state() { return s.voci[s.i]; },
    pushState(st) { s.voci = [...s.voci.slice(0, s.i + 1), st]; s.i++; },
    go(d) { setTimeout(() => { if (s.i + d < 0) { s.uscito = true; return; } s.i += d; s.alPop(); }, 3); },
  };
  const ocr = { style: { get display() { return s.ocr; } } };
  const document = { getElementById: () => ocr, querySelectorAll: () => s.aperte.map(id => ({ id })) };
  const f = new Function('history', 'document', 'window', 's', `let bulkMode = false;
    function exitBulkMode() { bulkMode = false; } function chiudiOCR() { s.ocr = 'none'; }
    function closeModal(id) { s.aperte = s.aperte.filter(x => x !== id); allineaStoria(); }
    function showScreen(id) { segnaSchermata(id); s.schermata = id; if (id !== HOME) bulkMode = false; }
    ${js.slice(inizio, fine)}
    return { vai: showScreen, closeModal, allineaStoria, selezione: v => { bulkMode = v; allineaStoria(); }, inSelezione: () => bulkMode };`)(
    history, document, { addEventListener: (_, fn) => { s.alPop = fn; } }, s);
  return { s, ...f, apri: id => { s.aperte.push(id); f.allineaStoria(); }, indietro: async () => { history.go(-1); await attesa(); } };
}

(async () => {
  let b = banco();
  b.vai('screen-dettaglio'); await attesa();
  b.vai('screen-modifica'); await attesa();
  await b.indietro(); verifica('modifica → dettaglio', b.s.schermata === 'screen-dettaglio');
  await b.indietro(); verifica('dettaglio → inventario', b.s.schermata === 'screen-inventario' && !b.s.uscito);
  await b.indietro(); verifica('inventario → esce', b.s.uscito);

  b = banco();
  for (const t of ['screen-spesa', 'screen-statistiche', 'screen-impostazioni']) { b.vai(t); await attesa(); }
  await b.indietro(); verifica('dopo tre schede un solo Indietro porta all\'inventario', b.s.schermata === 'screen-inventario' && b.s.i === 0);

  b = banco();
  b.vai('screen-scan'); await attesa(); b.vai('screen-conferma'); await attesa();
  await b.indietro(); verifica('conferma → fotocamera', b.s.schermata === 'screen-scan');
  b.vai('screen-conferma'); await attesa(); b.vai('screen-inventario'); await attesa();
  verifica('dopo il salvataggio la cronologia torna a zero', b.s.i === 0 && b.s.schermata === 'screen-inventario');
  await b.indietro(); verifica('… e un solo Indietro esce', b.s.uscito);

  b = banco();
  b.vai('screen-scan'); await attesa(); b.vai('screen-inventario'); b.vai('screen-dettaglio'); await attesa();
  verifica('ricerca con la fotocamera: dettaglio a un passo', b.s.i === 1 && b.s.schermata === 'screen-dettaglio');
  await b.indietro(); verifica('… e Indietro porta all\'inventario', b.s.schermata === 'screen-inventario');

  b = banco();
  b.vai('screen-impostazioni'); await attesa(); b.apri('modal-azzera'); await attesa();
  await b.indietro(); verifica('chiude solo la finestra', !b.s.aperte.length && b.s.schermata === 'screen-impostazioni' && b.s.i === 1);
  b.apri('modal-azzera'); await attesa(); b.closeModal('modal-azzera'); await attesa();
  verifica('finestra chiusa col suo pulsante: nessun passo in più', b.s.i === 1);

  b = banco();
  b.vai('screen-scan'); await attesa(); b.vai('screen-conferma'); await attesa(); b.s.ocr = 'flex'; b.allineaStoria(); await attesa();
  await b.indietro(); verifica('chiude la lettura della scadenza e resta in conferma', b.s.ocr === 'none' && b.s.schermata === 'screen-conferma');

  b = banco();
  b.selezione(true); await attesa(); await b.indietro();
  verifica('esce dalla selezione multipla', !b.inSelezione() && !b.s.uscito);

  b = banco();
  b.vai('screen-dettaglio'); await attesa(); b.vai('screen-inventario'); b.vai('screen-spesa'); b.vai('screen-inventario'); await attesa();
  b.vai('screen-dettaglio'); await attesa();
  verifica('spostamenti rapidi: cronologia allineata', b.s.i === 1);
  b.vai('screen-inventario'); await attesa(0); b.vai('screen-spesa'); await attesa(30);
  verifica('nuova schermata mentre la cronologia arretra: allineata', b.s.i === 1 && b.s.schermata === 'screen-spesa');

  b = banco([null, { livello: 1 }, { livello: 2 }]);
  b.allineaStoria(); await attesa(30);
  verifica('dopo un ricaricamento i passi vecchi spariscono', b.s.i === 0 && b.s.schermata === 'screen-inventario');

  verifica('i collegamenti ?tab= non si riapplicano a ogni Indietro', !/popstate', applyDeepLink/.test(js));
  console.log(ok + '/' + tot);
  process.exit(ok === tot ? 0 : 1);
})();
