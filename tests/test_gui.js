// Controlli statici sulla GUI: node tests/test_gui.js
// La barra delle schede era copiata in 5 schermate e in 4 copie le icone erano troncate:
// questo test fallisce se una copia torna o se un'icona perde pezzi.
const fs = require('fs');
const path = require('path');
const www = path.join(__dirname, '..', 'dispensa_manager', 'www');
const html = fs.readFileSync(path.join(www, 'index.html'), 'utf8');
const js = fs.readFileSync(path.join(www, 'app.js'), 'utf8');
const css = fs.readFileSync(path.join(www, 'style.css'), 'utf8');

let ok = 0, tot = 0;
function verifica(nome, vero) { tot++; if (vero) ok++; console.log((vero ? 'OK  ' : 'FAIL') + ' | ' + nome); }

// Scorre la pagina: se .content diventa un riquadro di scorrimento, Chrome trattiene il gesto e il telefono resta fermo (2.6.4)
const regoleContent = [...css.matchAll(/(?:^|[},])\s*\.content\s*\{([^}]*)\}/gm)].map(m => m[1]).join(';');
verifica('.content non trattiene lo scorrimento', regoleContent.length > 0 && !/overflow|overscroll/.test(regoleContent));
verifica('«tira per aggiornare» solo in cima alla pagina', /window\.scrollY > 0\) return/.test(js));
verifica('una sola barra delle schede', (html.match(/class="tab-bar"/g) || []).length === 1);

const barra = (html.match(/<nav class="tab-bar"[\s\S]*?<\/nav>/) || [''])[0];
const schede = [...barra.matchAll(/<div class="tab[^"]*" data-tab="([a-z]+)"[\s\S]*?<\/svg><span>([^<]+)<\/span><\/div>/g)];
verifica('sei schede', schede.length === 6);
verifica('ordine e nomi', schede.map(s => s[1]).join() === 'inventario,scan,spesa,statistiche,impostazioni,admin');

// elementi minimi per riconoscere l'icona (la casa ha tetto+porta, la scansione il riquadro+4 barre, ecc.)
const minimi = { inventario: 2, scan: 5, spesa: 3, statistiche: 3, impostazioni: 2, admin: 4 };
for (const s of schede) {
  const figli = (s[0].match(/<(path|line|rect|circle|polyline)\b/g) || []).length;
  verifica('icona completa: ' + s[1] + ' (' + figli + ' elementi, minimo ' + minimi[s[1]] + ')', figli >= minimi[s[1]]);
}
verifica("l'icona delle impostazioni e' un ingranaggio, non un punto", /data-tab="impostazioni"[\s\S]*?<path d="M19\.4 15/.test(barra));

// ogni scheda porta a una schermata che esiste e ha la sua scheda evidenziata
const mappa = [...js.matchAll(/'(screen-[a-z]+)': '([a-z]+)'/g)].map(m => [m[1], m[2]]);
verifica('mappa schermata→scheda coerente con la barra',
  mappa.length === 5 && mappa.every(([sch, tab]) => html.includes('id="' + sch + '"') && schede.some(s => s[1] === tab)));
verifica('showScreen aggiorna la barra', /function showScreen\(id\) \{[\s\S]{0,400}aggiornaTabBar\(id\)/.test(js));

verifica('colonna centrale su schermi larghi', /@media \(min-width: 700px\)[\s\S]*\.tab-bar \{ left: 50%/.test(css));
verifica("la regola per schermi larghi sta dopo la regola base di .tab-bar (altrimenti viene sovrascritta)",
  css.lastIndexOf('.tab-bar { left: 50%') > css.indexOf('.tab-bar {\n  position: fixed') || css.lastIndexOf('.tab-bar { left: 50%') > css.indexOf('.tab-bar {\r\n  position: fixed'));
verifica('campo chiave API con lo stile degli altri campi', /id="api-key-display" class="setting-input"/.test(html));
verifica('controlli nativi scuri in tema scuro', /\.dark \{ color-scheme: dark; \}/.test(css));

// Lista della spesa 2.2.0: tre sezioni, aggiunta, badge, nessun codice vecchio rimasto in app.js
const spesaJs = fs.readFileSync(path.join(www, 'spesa.js'), 'utf8');
const sw = fs.readFileSync(path.join(www, 'sw.js'), 'utf8');
for (const id of ['spesa-input', 'spesa-completa', 'spesa-da-comprare', 'spesa-suggeriti', 'spesa-carrello', 'badge-spesa']) {
  verifica('spesa: elemento #' + id, html.includes('id="' + id + '"'));
}
verifica('spesa.js caricato dopo app.js', html.indexOf('src="spesa.js') > html.indexOf('src="app.js'));
verifica('spesa.js network-first nel service worker', /includes\('spesa\.js'\)/.test(sw));
verifica('le funzioni della lista stanno solo in spesa.js', !/function caricaListaSpesa|function renderListaSpesa|function aggiungiSpesaManuale/.test(js) && /async function caricaListaSpesa/.test(spesaJs));
verifica('esiste una sola definizione di inviaListaSpesaTelegram', (js.match(/function inviaListaSpesaTelegram/g) || []).length + (spesaJs.match(/function inviaListaSpesaTelegram/g) || []).length === 1);
verifica('nessun prompt() per aggiungere alla lista', !/\bprompt\(/.test(spesaJs));
// ogni funzione chiamata da un onclick dell'HTML della spesa esiste
const htmlSpesa = html.slice(html.indexOf('id="screen-spesa"'), html.indexOf('SCREEN: Statistiche'));
const chiamate = new Set([...spesaJs.matchAll(/onclick="([a-zA-Z]+)\(/g), ...htmlSpesa.matchAll(/(?:onclick|onsubmit|oninput)="([a-zA-Z]+)\(/g)].map(m => m[1]));
const mancanti = [...chiamate].filter(f => !new RegExp('function ' + f + '\\b').test(spesaJs + js + (fs.readFileSync(path.join(www, 'scanner.js'), 'utf8'))));
verifica('funzioni degli onclick della spesa definite (' + [...chiamate].length + ')' + (mancanti.length ? ' — mancano: ' + mancanti.join() : ''), mancanti.length === 0);

// Admin: stato della lista condivisa con Home Assistant (2.3.0)
verifica('admin: card della lista condivisa', html.includes('id="spesa-sync-stato"') && html.includes('sincronizzaOra()'));
verifica('admin: funzioni della card definite in spesa.js', /function caricaSpesaSync/.test(spesaJs) && /function sincronizzaOra/.test(spesaJs));
verifica('admin: lo stato si carica con il pannello', /caricaBackupStatus\(\), caricaSpesaSync\(\)/.test(js));
verifica('voci arrivate dal telefono hanno la loro etichetta', /origine === 'widget'/.test(spesaJs));

// Posizioni (2.4.0)
const POSIZ = ['Dispensa', 'Frigo', 'Freezer', 'Saponi', 'Altro'];
for (const id of ['conf-posizione', 'mod-posizione']) {
  const sel = (html.match(new RegExp('<select id="' + id + '"[\\s\\S]*?</select>')) || [''])[0];
  verifica('menu ' + id + ' con le cinque posizioni', POSIZ.every(p => sel.includes('value="' + p + '"')));
}
verifica('filtri per Saponi e Altro', html.includes("setFiltro('saponi')") && html.includes("setFiltro('altro')"));
verifica('azioni in blocco verso Saponi e Altro', html.includes("bulkMoveTo('Saponi')") && html.includes("bulkMoveTo('Altro')"));
verifica('Freezer si legge «Congelatore»', /Freezer: \{[^}]*l: 'Congelatore'/.test(js));
verifica('una sola tabella delle posizioni, usata anche dalla spesa', (js.match(/const POS = \{/g) || []).length === 1 && /POS\[p\]/.test(spesaJs));
verifica('banner e modale di riclassifica', html.includes('id="riclass-banner"') && html.includes('id="modal-riclass"') && /function applicaRiclassifica/.test(js));
verifica('«Sposta» non scarta i non selezionati', /const ignora = soloIgnora \?/.test(js));
verifica('service worker aggiornato', /dispensa-v1[5-9]/.test(sw));

// Dieta, valori nutrizionali e nuovo inventario (2.5.0)
for (const id of ['dieta-select', 'risc-banner', 'conf-dieta', 'conf-ingredienti', 'conf-ingr-esito', 'modal-azzera', 'azzera-conferma', 'azzera-vai',
                  'set-dieta', 'arr-stato', 'inv-stato', 'inv-azzera-btn', 'inv-annulla-btn', 'inv-termina-btn', 'ver-footer']) {
  verifica('elemento #' + id + ' presente', html.includes('id="' + id + '"'));
}
verifica('ogni id della pagina e\' unico', (() => { const ids = [...html.matchAll(/ id="([^"]+)"/g)].map(m => m[1]); return ids.length === new Set(ids).size; })());
for (const f of ['badgeDieta', 'adattoDieta', 'renderDietaDettaglio', 'renderDietaConferma', 'aggiornaStatoInventario', 'apriAzzera', 'eseguiAzzera',
                 'annullaAzzeramento', 'terminaRiscansione', 'avviaRaccoltaDati', 'salvaIngredienti', 'impostaGiudizio', 'anteprimaIngredienti', 'salvaDietaProfilo']) {
  verifica('funzione ' + f + ' definita', new RegExp('function ' + f + '\\(').test(js));
}
verifica('la lista mostra il badge di dieta', js.includes('${badgeHtml}${badgeDieta(p)}'));
verifica('il dettaglio mostra il riquadro dieta', js.includes('renderDietaDettaglio(p) + renderNutriments(p)'));
verifica('la conferma mostra il giudizio', /renderDietaConferma\(prodotto\);\s*showScreen\('screen-conferma'\)/.test(js));
verifica('il salvataggio manda ingredienti e dati di Open Food Facts', js.includes('ingredienti: (document.getElementById') && js.includes('off_dati: prodottoCorrente.off_dati'));
verifica('il salvataggio controlla la risposta del server', js.includes("if (!resp.ok) throw new Error('salvataggio')"));
verifica('azzeramento: serve scrivere AZZERA', js.includes("toUpperCase() !== 'AZZERA'") && /id="azzera-vai"[^>]*disabled/.test(html));
verifica('azzeramento: c\'e\' l\'annulla', /toastUndo\([^\n]*annullaLotto\(d\.lotto\)/.test(js));
verifica('i prodotti che non sono cibo non hanno badge di dieta', /function nonCibo[^\n]*Saponi[^\n]*Altro/.test(js) && /function badgeDieta[^\n]*\n[^\n]*nonCibo/.test(js));
verifica('la dieta non si legge mai dal nome per dire «vegano» senza dati: nessun valore «si» di default', !/dieta:\s*\{[^}]*vegano:\s*'si'/.test(js));
verifica('service worker con cache nuova', /dispensa-v1[7-9]/.test(sw));
// Lista della spesa di Alexa (2.6.0)
for (const id of ['alexa-sync-stato', 'alexa-entity', 'alexa-anteprima', 'alexa-btn-anteprima', 'alexa-btn-attiva', 'alexa-btn-pausa']) {
  verifica('elemento #' + id + ' presente', html.includes('id="' + id + '"'));
}
verifica('conferma disabilitata finche non si guarda l\'anteprima', /id="alexa-btn-attiva"[^>]*disabled/.test(html));
for (const f of ['_descriviAlexa', 'disegnaAlexa', 'alexaAnteprima', 'alexaAttiva', 'alexaDisattiva', 'alexaCambiata']) {
  verifica('funzione ' + f + ' definita', new RegExp('function ' + f + '\\(').test(spesaJs));
}
verifica('l\'attivazione richiede l\'anteprima guardata', spesaJs.includes('if (!_alexaAnteprimaOk)') && spesaJs.includes('conferma: true'));
verifica('cambiando lista l\'anteprima non vale piu', /function alexaCambiata[^}]*_alexaAnteprimaOk = false/.test(spesaJs));
verifica('lo stato dell\'admin disegna anche Alexa', spesaJs.includes('disegnaAlexa(d.alexa)'));

console.log(ok + '/' + tot);
process.exit(ok === tot ? 0 : 1);
