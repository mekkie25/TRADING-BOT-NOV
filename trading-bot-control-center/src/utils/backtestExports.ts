import type { BacktestResult } from '../types';

function safeFilename(value: string): string {
  return value.replace(/[<>:"/\\|?*\x00-\x1F]/g, '-').trim() || 'backtest';
}

export function downloadCompactBacktestJson(result: BacktestResult): void {
  const blob = new Blob([JSON.stringify(result)], {
    type: 'application/json;charset=utf-8',
  });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = `${safeFilename(result.id)}.json`;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function escapeHtml(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function displayValue(value: unknown): string {
  if (value === null) return 'null';
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}

function renderValue(label: string, value: unknown, depth = 2): string {
  const headingLevel = Math.min(depth, 4);
  const heading = `<h${headingLevel}>${escapeHtml(label)}</h${headingLevel}>`;

  if (Array.isArray(value)) {
    if (value.length === 0) {
      return `<section>${heading}<p class="empty">No data</p></section>`;
    }

    if (value.every((item) => item !== null && typeof item === 'object' && !Array.isArray(item))) {
      const records = value as Array<Record<string, unknown>>;
      const columns = [...new Set(records.flatMap((record) => Object.keys(record)))];
      const table = `<div class="table-wrap"><table><thead><tr>${columns
        .map((column) => `<th>${escapeHtml(column)}</th>`)
        .join('')}</tr></thead><tbody>${records
        .map(
          (record) =>
            `<tr>${columns
              .map((column) => `<td>${escapeHtml(displayValue(record[column]))}</td>`)
              .join('')}</tr>`
        )
        .join('')}</tbody></table></div>`;
      return `<section>${heading}${table}</section>`;
    }

    return `<section>${heading}<ol>${value
      .map((item) => `<li>${escapeHtml(displayValue(item))}</li>`)
      .join('')}</ol></section>`;
  }

  if (value !== null && typeof value === 'object') {
    const entries = Object.entries(value as Record<string, unknown>);
    if (entries.length === 0) {
      return `<section>${heading}<p class="empty">No data</p></section>`;
    }
    return `<section>${heading}${entries
      .map(([key, entry]) => renderValue(key, entry, depth + 1))
      .join('')}</section>`;
  }

  return `<section class="field"><strong>${escapeHtml(label)}:</strong> ${escapeHtml(
    displayValue(value)
  )}</section>`;
}

export function printBacktestReport(result: BacktestResult): void {
  const reportWindow = window.open('', '_blank');
  if (!reportWindow) {
    throw new Error('The report window was blocked. Allow pop-ups and try again.');
  }

  const title = `${result.name} — Backtest report`;
  const body = Object.entries(result)
    .map(([key, value]) => renderValue(key, value))
    .join('');
  reportWindow.document.open();
  reportWindow.document.write(`<!doctype html>
    <html lang="en">
      <head>
        <meta charset="utf-8">
        <title>${escapeHtml(title)}</title>
        <style>
          :root { color-scheme: light; font-family: Arial, sans-serif; color: #172033; }
          body { margin: 24px auto; max-width: 1100px; padding: 0 24px; font-size: 11px; }
          h1 { font-size: 22px; margin: 0 0 20px; }
          h2 { font-size: 17px; margin: 24px 0 10px; border-bottom: 1px solid #cbd5e1; padding-bottom: 5px; }
          h3 { font-size: 14px; margin: 16px 0 8px; }
          h4 { font-size: 12px; margin: 12px 0 6px; }
          section { margin: 8px 0 14px; break-inside: avoid; }
          .field { margin: 5px 0; overflow-wrap: anywhere; }
          .empty { color: #64748b; font-style: italic; }
          .table-wrap { overflow: visible; }
          table { border-collapse: collapse; width: 100%; margin: 6px 0 12px; }
          th, td { border: 1px solid #cbd5e1; padding: 4px 6px; text-align: left; vertical-align: top; overflow-wrap: anywhere; }
          th { background: #f1f5f9; }
          ol { margin: 4px 0; padding-left: 20px; }
          li { margin: 3px 0; overflow-wrap: anywhere; }
          @media print {
            body { max-width: none; margin: 0; padding: 0; font-size: 9px; }
            h2 { break-after: avoid; }
            thead { display: table-header-group; }
            tr { break-inside: avoid; }
            .table-wrap { overflow: visible; }
          }
        </style>
      </head>
      <body><h1>${escapeHtml(title)}</h1>${body}</body>
    </html>`);
  reportWindow.document.close();
  reportWindow.focus();
  reportWindow.setTimeout(() => reportWindow.print(), 250);
}
