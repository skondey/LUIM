'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { slugify } = require('./slugify');

test('lowercases and joins words with dashes', () => {
  assert.equal(slugify('Hello, World!'), 'hello-world');
});

test('collapses spaces and trims dashes', () => {
  assert.equal(slugify('  Many   spaces here  '), 'many-spaces-here');
});

test('empty input gives an empty slug', () => {
  assert.equal(slugify(''), '');
});
