import type { BacktestResult, PooledBacktestResult } from '../types';

const APP_VERSION = '1.0.0';
const EXPORT_NOTICE =
  'Prototype results - unverified; do not treat as proven performance.';
const MAX_JSON_PART_BYTES = 7.5 * 1024 * 1024;
const LARGE_ARRAY_BYTES = 128 * 1024;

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

function downloadJsonFile(filename: string, value: unknown): void {
  const blob = new Blob([JSON.stringify(value, null, 2)], {
    type: 'application/json;charset=utf-8',
  });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function extractLargeArrays(
  value: unknown,
  path: string,
  arrays: Array<{ path: string; values: unknown[] }>,
  thresholdBytes: number
): unknown {
  if (Array.isArray(value)) {
    const bytes = new TextEncoder().encode(JSON.stringify(value)).length;
    if (value.length > 0 && bytes >= thresholdBytes) {
      arrays.push({ path, values: value });
      return { splitArrayPath: path, itemCount: value.length };
    }
    return value.map((item, index) =>
      extractLargeArrays(item, `${path}[${index}]`, arrays, thresholdBytes)
    );
  }
  if (value !== null && typeof value === 'object') {
    return Object.fromEntries(
      Object.entries(value as Record<string, unknown>).map(([key, child]) => [
        key,
        extractLargeArrays(child, path ? `${path}.${key}` : key, arrays, thresholdBytes),
      ])
    );
  }
  return value;
}

function chunkArray(
  values: unknown[],
  baseBytes: number
): Array<{ offset: number; values: unknown[] }> {
  const availableBytes = Math.max(256 * 1024, MAX_JSON_PART_BYTES - baseBytes - 128 * 1024);
  const chunks: Array<{ offset: number; values: unknown[] }> = [];
  let offset = 0;
  let current: unknown[] = [];
  let currentBytes = 2;
  for (const value of values) {
    const valueBytes = new TextEncoder().encode(JSON.stringify(value)).length + 1;
    if (current.length && currentBytes + valueBytes > availableBytes) {
      chunks.push({ offset, values: current });
      offset += current.length;
      current = [];
      currentBytes = 2;
    }
    current.push(value);
    currentBytes += valueBytes;
  }
  if (current.length) chunks.push({ offset, values: current });
  return chunks;
}

function splitUtf8Text(text: string, maximumBytes: number): string[] {
  const encoder = new TextEncoder();
  const chunks: string[] = [];
  let chunk = '';
  let size = 0;
  for (const character of text) {
    const characterSize = encoder.encode(character).length;
    if (chunk && size + characterSize > maximumBytes) {
      chunks.push(chunk);
      chunk = '';
      size = 0;
    }
    chunk += character;
    size += characterSize;
  }
  if (chunk) chunks.push(chunk);
  return chunks;
}

export function downloadFullBacktestJson(
  exportData: Record<string, unknown>,
  resultId: string
): number {
  const fullExport = {
    exportMetadata: {
      appVersion: APP_VERSION,
      exportedAt: new Date().toISOString(),
      notice: EXPORT_NOTICE,
      candlesIncluded: false,
      candlesNote: 'Candle data is not included in this export.',
      ...(exportData.exportMetadata as Record<string, unknown> | undefined),
    },
    ...exportData,
  };
  const serialized = JSON.stringify(fullExport, null, 2);
  if (new TextEncoder().encode(serialized).length <= 8 * 1024 * 1024) {
    downloadJsonFile(`${safeFilename(resultId)}-full.json`, fullExport);
    return 1;
  }

  const largeArrays: Array<{ path: string; values: unknown[] }> = [];
  const baseData = extractLargeArrays(fullExport, '', largeArrays, LARGE_ARRAY_BYTES);
  const baseBytes = new TextEncoder().encode(JSON.stringify(baseData)).length;
  if (baseBytes >= MAX_JSON_PART_BYTES) {
    const textChunks = splitUtf8Text(serialized, 3.5 * 1024 * 1024);
    textChunks.forEach((jsonTextChunk, index) => {
      downloadJsonFile(
        `${safeFilename(resultId)}-full-part-${index + 1}-of-${textChunks.length}.json`,
        {
          partNumber: index + 1,
          partCount: textChunks.length,
          instructions:
            'Join jsonTextChunk values in part order to reconstruct the complete JSON export.',
          jsonTextChunk,
        }
      );
    });
    return textChunks.length;
  }
  const sections = largeArrays.flatMap((array) =>
    chunkArray(array.values, baseBytes).map((chunk) => ({
      path: array.path,
      offset: chunk.offset,
      items: chunk.values,
    }))
  );
  const parts: Array<{ baseData?: unknown; sections: typeof sections }> = [];
  let currentSections: typeof sections = [];
  let currentBytes = baseBytes;
  for (const section of sections) {
    const sectionBytes = new TextEncoder().encode(JSON.stringify(section)).length;
    if (currentSections.length && currentBytes + sectionBytes > MAX_JSON_PART_BYTES) {
      parts.push({ baseData: parts.length === 0 ? baseData : undefined, sections: currentSections });
      currentSections = [];
      currentBytes = baseBytes;
    }
    currentSections.push(section);
    currentBytes += sectionBytes;
  }
  if (currentSections.length || parts.length === 0) {
    parts.push({ baseData: parts.length === 0 ? baseData : undefined, sections: currentSections });
  }

  parts.forEach((part, index) => {
    downloadJsonFile(`${safeFilename(resultId)}-full-part-${index + 1}-of-${parts.length}.json`, {
      partNumber: index + 1,
      partCount: parts.length,
      instructions:
        'Use baseData from part 1 and restore each section.items array at section.path and section.offset.',
      baseData: part.baseData,
      sections: part.sections,
    });
  });
  return parts.length;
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

export function printBacktestReport(
  result: BacktestResult | PooledBacktestResult,
  fullRunSettings?: unknown,
  targetWindow?: Window
): void {
  const reportWindow = targetWindow ?? window.open('', '_blank');
  if (!reportWindow) {
    throw new Error('The report window was blocked. Allow pop-ups and try again.');
  }

  const title = `${result.name} — Backtest report`;
  const exportMetadata = {
    appVersion: APP_VERSION,
    exportedAt: new Date().toISOString(),
    notice: EXPORT_NOTICE,
  };
  const pooled = result.kind === 'pooled';
  const sections: Array<[string, unknown]> = [
    ['Run settings', fullRunSettings ?? result.config],
    ...(pooled
      ? [['Batch summary and instrument dates', result.batchData] as [string, unknown]]
      : [['Data quality', result.dataQuality] as [string, unknown]]),
    ['Overview', result.overview],
    ['Market Conditions', result.marketConditions],
    [
      'SL/TP Optimizer',
      { heatmapTable: result.slTpOptimizer, acsFactorTable: result.acsFactorRecommendation },
    ],
    ['MAE/MFE and hindsight-after-exit', { maeMfe: result.maeMfe, afterExitAnalysis: result.afterExitAnalysis }],
    ['Setup Grades', result.setupGrades],
    ['Robustness', result.robustness],
    ['Trades', result.trades],
    ['Warnings and notes', result.assumptions],
    ...(!pooled ? [['Skipped signals', result.skippedSignals] as [string, unknown]] : []),
  ];
  const body =
    renderValue('Export details', exportMetadata) +
    `<p class="note">Charts and heatmaps are printed as their underlying data tables.</p>` +
    sections
      .map(([key, value], index) =>
        `<div class="${index === 0 ? 'settings-page' : ''}">${renderValue(key, value)}</div>`
      )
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
          section { margin: 8px 0 14px; }
          .settings-page { page-break-after: always; }
          .note { color: #64748b; font-size: 10px; }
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
