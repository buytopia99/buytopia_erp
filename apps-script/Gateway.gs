// BUYTOPIA ERP — database gateway for the "BUYTOPIA ERP Database" spreadsheet.
// Deployed as a Web app (Execute as: Me). The ERP server calls it with a secret token.
// The TOKEN below is a placeholder in git; the real one lives in data/config.json (git-ignored).

const SHEET_ID = '1gtXSz9W6TCqsHnpC8BdEjCRVGpTVkf4DHAVHGuRyiD0';
const TOKEN = '__TOKEN__';

function doPost(e) {
  let out;
  try {
    const req = JSON.parse(e.postData.contents);
    if (req.token !== TOKEN) throw new Error('unauthorized');
    const lock = LockService.getScriptLock();
    lock.waitLock(30000);
    try {
      if (req.action === 'readAll') out = readAll_();
      else if (req.action === 'apply') out = apply_(req.changes || {});
      else throw new Error('unknown action');
    } finally {
      lock.releaseLock();
    }
  } catch (err) {
    out = { error: String(err) };
  }
  return ContentService.createTextOutput(JSON.stringify(out)).setMimeType(ContentService.MimeType.JSON);
}

function doGet() {
  return ContentService.createTextOutput('BUYTOPIA ERP gateway: POST only.');
}

// Returns every tab as an array of rows (first row = headers).
function readAll_() {
  const tables = {};
  SpreadsheetApp.openById(SHEET_ID).getSheets().forEach(function (sh) {
    tables[sh.getName()] = sh.getDataRange().getValues();
  });
  return { tables: tables };
}

// changes = { tabName: { text: [colIndexes], upserts: [[row...]], deletes: [firstColumnValue...] } }
function apply_(changes) {
  const ss = SpreadsheetApp.openById(SHEET_ID);
  const done = {};
  Object.keys(changes).forEach(function (name) {
    const c = changes[name];
    const sh = ss.getSheetByName(name);
    if (!sh) throw new Error('missing tab: ' + name);
    const nCols = sh.getLastColumn();
    const last = sh.getLastRow();
    const index = {};
    if (last > 1) {
      sh.getRange(2, 1, last - 1, 1).getValues().forEach(function (r, i) { index[String(r[0])] = i + 2; });
    }
    const formats = [];
    for (let i = 0; i < nCols; i++) formats.push((c.text || []).indexOf(i) >= 0 ? '@' : 'General');
    let next = last + 1;
    (c.upserts || []).forEach(function (row) {
      const key = String(row[0]);
      let r = index[key];
      if (!r) {
        r = next++;
        index[key] = r;
        if (sh.getMaxRows() < r) sh.insertRowsAfter(sh.getMaxRows(), r - sh.getMaxRows());
      }
      const rng = sh.getRange(r, 1, 1, nCols);
      rng.setNumberFormats([formats]);
      rng.setValues([row]);
    });
    const rowsToDelete = (c.deletes || []).map(function (k) { return index[String(k)]; })
      .filter(function (r) { return r; }).sort(function (a, b) { return b - a; });
    rowsToDelete.forEach(function (r) { sh.deleteRow(r); });
    done[name] = (c.upserts || []).length + rowsToDelete.length;
  });
  return { ok: true, applied: done };
}
