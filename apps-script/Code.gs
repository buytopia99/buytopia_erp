// BUYTOPIA ERP — read-only helper functions for the Sales spreadsheet.
// These functions only READ data. They do not change any cell.

const SS_ID = '1WOFiv8mOVGOOriBJDUgiUmI9b5qUkaf-AKKCGHvRSZU';

function openSpreadsheet_() {
  return SpreadsheetApp.openById(SS_ID);
}

function openSheet_(sheetName) {
  const sheet = openSpreadsheet_().getSheetByName(sheetName);
  if (!sheet) {
    throw new Error('Sheet not found: ' + sheetName);
  }
  return sheet;
}

// Lists every tab with its last used row and column.
function listSheets() {
  return openSpreadsheet_().getSheets().map(function (s) {
    return { name: s.getName(), lastRow: s.getLastRow(), lastColumn: s.getLastColumn() };
  });
}

// Returns the header row of a tab as an array.
function getHeaders(sheetName) {
  const sheet = openSheet_(sheetName);
  return sheet.getRange(1, 1, 1, sheet.getLastColumn()).getValues()[0];
}

// Counts non-empty values in the first column, excluding the header.
function countRecords(sheetName) {
  const sheet = openSheet_(sheetName);
  if (sheet.getLastRow() < 2) {
    return 0;
  }
  const values = sheet.getRange(2, 1, sheet.getLastRow() - 1, 1).getValues();
  return values.filter(function (row) {
    return String(row[0]).trim() !== '';
  }).length;
}

// Finds the first row whose value in a column matches. Returns the row number or -1.
function findRow(sheetName, columnNumber, value) {
  const sheet = openSheet_(sheetName);
  if (sheet.getLastRow() < 2) {
    return -1;
  }
  const values = sheet.getRange(2, columnNumber, sheet.getLastRow() - 1, 1).getValues();
  for (let i = 0; i < values.length; i++) {
    if (String(values[i][0]).trim() === String(value).trim()) {
      return i + 2;
    }
  }
  return -1;
}

// Prints a summary of every tab to the execution log.
function logSummary() {
  Logger.log(JSON.stringify(listSheets(), null, 2));
}
