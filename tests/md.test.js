// node tests/md.test.js  — Markdown renderer used for chat answers (model output is untrusted).
const assert = require('assert');
const { renderMd } = require('../ui/md.js');

// XSS: raw HTML is escaped, never emitted
let o = renderMd('<script>alert(1)</script> <img src=x onerror=alert(1)>');
assert(!o.includes('<script') && !o.includes('<img') && o.includes('&lt;script&gt;'), o);
// only http(s) links; javascript: stays plain text
o = renderMd('[x](javascript:alert(1)) [ok](https://example.com)');
assert(!/href="javascript/.test(o) && o.includes('href="https://example.com"') && o.includes('rel="noopener noreferrer"'), o);
// the pasted answer's constructs
o = renderMd('**太字** と *斜体* と `code`\n\n### 見出し\n1. one\n2. two\n\n- a\n- b\n\n---\n\n| h1 | h2 |\n|---|---|\n| c1 | c2 |');
for (const t of ['<strong>太字</strong>', '<em>斜体</em>', '<code>code</code>', '<h4>見出し</h4>', '<ol><li>one</li><li>two</li></ol>',
                 '<ul><li>a</li><li>b</li></ul>', '<hr>', '<table>', '<th>h1</th>', '<td>c2</td>'])
  assert(o.includes(t), t + ' not in ' + o);
assert(!o.includes('**') && !o.includes('###'), o);
// fenced code is escaped and not re-formatted
o = renderMd('```python\nx = "<b>**no**</b>"\n```');
assert(o.includes('<pre><code>') && o.includes('&lt;b&gt;**no**&lt;/b&gt;') && !o.includes('<strong>'), o);
// inline code content is not formatted; unterminated fence does not hang
assert(renderMd('`**x**`').includes('<code>**x**</code>'));
assert(renderMd('```\nunterminated').includes('<pre>'));
// snake_case and math-ish asterisks are left alone
assert(renderMd('my_var_name and 2*3*4').includes('my_var_name'));
console.log('md.test.js ok');
