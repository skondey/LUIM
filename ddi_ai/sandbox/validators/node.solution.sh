#!/bin/sh
# Reference solution (node): must pass validators/node.sh.
set -e
cat > /workspace/slugify.js <<'JS'
'use strict';

function slugify(text) {
  return text.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '');
}

module.exports = { slugify };
JS
