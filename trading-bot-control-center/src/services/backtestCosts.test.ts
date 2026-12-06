import assert from 'node:assert/strict';
import test from 'node:test';

import {
  EMPTY_COST_SETTINGS,
  costInputValue,
  costsPayload,
  parseCostInput,
} from './backtestCosts';

test('blank cost boxes stay null so the server uses the instrument default', () => {
  assert.equal(parseCostInput(''), null);
  assert.equal(parseCostInput('   '), null);
  assert.deepEqual(costsPayload(EMPTY_COST_SETTINGS), {
    spreadPips: null,
    commissionPerLot: null,
    slippagePips: null,
    swapPerNight: 0,
  });
});

test('a typed number is sent as a manual override', () => {
  assert.equal(parseCostInput('0.4'), 0.4);
  assert.equal(parseCostInput('0'), 0);
  assert.equal(costInputValue(1.2), 1.2);
  assert.equal(costInputValue(null), '');
});

test('invalid text falls back to auto instead of sending a bad number', () => {
  assert.equal(parseCostInput('abc'), null);
  assert.equal(parseCostInput('-1'), null);
});
