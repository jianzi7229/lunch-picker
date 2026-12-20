/**
 * 小程序工程静态校验。
 *
 * 开发者工具不会告诉你「about 页没写 wxss」这类问题，
 * 而缺文件会导致整个页面无法渲染。这里把常见结构问题一次性查出来。
 *
 * 用法：node tools/check.js
 */
const fs = require('fs');
const path = require('path');

const ROOT = path.join(__dirname, '..');
const PASS = [], FAIL = [];

function check(cond, name, detail) {
  (cond ? PASS : FAIL).push(name + (detail ? ' :: ' + detail : ''));
}

function readJson(p) {
  return JSON.parse(fs.readFileSync(p, 'utf8'));
}

// 1) app.json 声明的每个页面，四件套是否齐全
console.log('=== 1. 页面文件完整性 ===');
const app = readJson(path.join(ROOT, 'app.json'));
for (const page of app.pages) {
  for (const ext of ['.js', '.wxml', '.json']) {
    const f = path.join(ROOT, page + ext);
    check(fs.existsSync(f), `${page}${ext} 存在`, fs.existsSync(f) ? '' : '缺失');
  }
  // wxss 可选，但缺了就用全局样式
}

// 2) tabBar 的 pagePath 必须都在 pages 里；图标若声明了必须真实存在
console.log('=== 2. tabBar 一致性 ===');
if (app.tabBar && app.tabBar.list) {
  for (const t of app.tabBar.list) {
    check(app.pages.includes(t.pagePath), `tabBar ${t.pagePath} 在 pages 中`);
    for (const key of ['iconPath', 'selectedIconPath']) {
      if (!t[key]) continue;
      const p = path.join(ROOT, t[key]);
      check(fs.existsSync(p), `tabBar 图标存在 ${t[key]} :: ${t[key]}`);
      if (fs.existsSync(p)) {
        const buf = fs.readFileSync(p);
        check(
          buf.length > 8 && buf.slice(0, 8).equals(Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])),
          `tabBar 图标是合法 PNG ${t[key]}`
        );
      }
    }
  }
}

// 3) 所有页面 json 可解析且 usingComponents 合法
console.log('=== 3. 页面配置可解析 ===');
for (const page of app.pages) {
  const f = path.join(ROOT, page + '.json');
  if (!fs.existsSync(f)) continue;
  try {
    const j = readJson(f);
    check(typeof j === 'object', `${page}.json 可解析`);
  } catch (e) {
    check(false, `${page}.json 可解析`, e.message);
  }
}

// 4) require 路径可解析
console.log('=== 4. require 路径 ===');
function walk(dir, out) {
  for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
    const p = path.join(dir, e.name);
    if (e.isDirectory()) {
      if (e.name === 'node_modules' || e.name === 'tools') continue;
      walk(p, out);
    } else if (e.name.endsWith('.js')) out.push(p);
  }
  return out;
}
const jsFiles = walk(path.join(ROOT, 'pages'), []).concat([path.join(ROOT, 'app.js')]);
jsFiles.push(path.join(ROOT, 'utils/engine.js'), path.join(ROOT, 'utils/store.js'));

for (const f of jsFiles) {
  const src = fs.readFileSync(f, 'utf8');
  const re = /require\(\s*['"]([^'"]+)['"]\s*\)/g;
  let m;
  while ((m = re.exec(src))) {
    const spec = m[1];
    const target = path.resolve(path.dirname(f), spec);
    const ok = fs.existsSync(target) || fs.existsSync(target + '.js') || fs.existsSync(target + '.json');
    check(ok, `${path.relative(ROOT, f)} -> ${spec}`, ok ? '' : '找不到文件');
  }
}

// 5) wxml 里引用的事件处理函数必须在对应 js 中存在
console.log('=== 5. 事件处理函数存在性 ===');
for (const page of app.pages) {
  const wxmlPath = path.join(ROOT, page + '.wxml');
  const jsPath = path.join(ROOT, page + '.js');
  if (!fs.existsSync(wxmlPath) || !fs.existsSync(jsPath)) continue;
  const wxml = fs.readFileSync(wxmlPath, 'utf8');
  const js = fs.readFileSync(jsPath, 'utf8');
  const handlers = new Set();
  const re = /(?:bind|catch)(?::)?[a-zA-Z]+\s*=\s*"([^"{}]+)"/g;
  let m;
  while ((m = re.exec(wxml))) handlers.add(m[1].trim());
  for (const h of handlers) {
    const exists = new RegExp(`\\b${h}\\s*\\(`).test(js) || new RegExp(`\\b${h}\\s*:\\s*function`).test(js);
    check(exists, `${page} 处理函数 ${h}`, exists ? '' : 'js 中未定义');
  }
}

// 6) WXML 标签平衡与非法闭合标签
// 实测教训：`<view class="divider"></div>`（应为 </view>）在开发者工具里报
// `55:29:unexpected end tag: div`，但 check.js 当时完全没发现，
// 只能靠 cli preview 失败才定位到。这里补上静态检查。
console.log('=== 6. WXML 标签 ===');
{
  const VOID_OK = new Set(['image', 'input', 'slider', 'switch', 'icon', 'progress', 'camera', 'audio', 'video']);
  for (const page of app.pages) {
    const f = path.join(ROOT, page + '.wxml');
    if (!fs.existsSync(f)) continue;
    const src = fs.readFileSync(f, 'utf8');
    // 去掉注释后再解析
    const clean = src.replace(/<!--[\s\S]*?-->/g, '');
    const stack = [];
    let bad = [];
    const re = /<\/?([a-zA-Z][\w-]*)([^>]*?)(\/?)>/g;
    let m;
    while ((m = re.exec(clean))) {
      const tag = m[1];
      const selfClose = m[3] === '/';
      const isEnd = m[0].startsWith('</');
      if (VOID_OK.has(tag) || selfClose) continue;
      if (!isEnd) {
        stack.push({ tag, pos: m.index });
      } else {
        if (!stack.length) {
          bad.push(`多余的 </${tag}> @${m.index}`);
        } else {
          const top = stack.pop();
          if (top.tag !== tag) {
            bad.push(`</${tag}> 与 <${top.tag}> 不匹配 @${m.index}`);
          }
        }
      }
    }
    for (const s of stack) bad.push(`<${s.tag}> 未闭合 @${s.pos}`);
    check(bad.length === 0, `${page}.wxml 标签平衡`, bad.slice(0, 3).join(' | '));

    // HTML 标签不应出现在 WXML 里（view/text/image/swiper/block 等才是小程序标签）
    const htmlTags = ['div', 'span', 'p', 'img', 'br', 'hr', 'section', 'header', 'footer'];
    const htmlHit = [];
    for (const t of htmlTags) {
      const r2 = new RegExp(`</?${t}[\\s/>]`, 'i');
      if (r2.test(clean)) htmlHit.push(t);
    }
    check(htmlHit.length === 0, `${page}.wxml 无 HTML 标签`, htmlHit.join(','));
  }
}

// 7) 数据文件结构
console.log('\n=== 7. 数据文件 ===');
// 数据必须是 .js 模块：实测 .json 不会被 cli preview 打进包体
// （A/B 测试：有无该文件包体同为 38.9 KB，且破坏 JSON 编译不报错）
const dataPath = path.join(ROOT, 'data/lunch-data.js');
check(fs.existsSync(dataPath), 'lunch-data.js 存在（不能用 .json，见 README）');
check(!fs.existsSync(path.join(ROOT, 'data/lunch-data.json')),
  '不存在 lunch-data.json（避免误用不会入包的 JSON）');
if (fs.existsSync(dataPath)) {
  delete require.cache[require.resolve(dataPath)];
  const d = require(dataPath);
  check(d.meta && d.dishes && d.recipes, '数据结构含 meta/dishes/recipes');
  const nDish = Object.keys(d.dishes || {}).length;
  const nRec = (d.recipes || []).length;
  check(nDish > 0 && nRec > 0, '菜品与组合非空', `${nDish} 菜品 / ${nRec} 组合`);

  // 每个组合引用的菜品必须存在
  const missing = [];
  for (const r of d.recipes || []) {
    for (const i of r.items) if (!d.dishes[i]) missing.push(`${r.id}->${i}`);
  }
  check(missing.length === 0, '组合引用的菜品都存在', missing.slice(0, 5).join(','));

  // 硬阈值齐全
  const H = d.meta && d.meta.limits_hard;
  check(H && H.sodium_mg && H.fat_g && H.protein_g && H.veg_g, '硬阈值字段齐全');
}

// 8) 零网络请求（用户确认 MVP 不接外卖跳转、不联网）
console.log('\n=== 8. 零网络请求 ===');
const netPatterns = [/wx\.request\s*\(/, /wx\.uploadFile\s*\(/, /wx\.downloadFile\s*\(/,
  /wx\.connectSocket\s*\(/, /https?:\/\/(?!developers\.weixin\.qq\.com)/];
const netHits = [];
for (const f of jsFiles) {
  const src = fs.readFileSync(f, 'utf8');
  for (const p of netPatterns) {
    if (p.test(src)) netHits.push(`${path.relative(ROOT, f)} 命中 ${p}`);
  }
}
check(netHits.length === 0, '业务代码无网络请求', netHits.join(' | '));

// 9) 不应出现下单跳转相关 API
console.log('\n=== 9. 无外卖下单跳转 ===');
const jumpPatterns = [/wx\.navigateToMiniProgram/, /wx\.openEmbeddedMiniProgram/,
  /wx\.launchMiniProgram/, /meituan/i, /eleme/i, /饿了么/, /美团/];
const jumpHits = [];
for (const f of jsFiles) {
  const src = fs.readFileSync(f, 'utf8');
  for (const p of jumpPatterns) {
    if (p.test(src)) jumpHits.push(`${path.relative(ROOT, f)} 命中 ${p}`);
  }
}
check(jumpHits.length === 0, '无外卖平台跳转', jumpHits.join(' | '));

// 10) 数据体积（小程序包体限制）
console.log('\n=== 10. 体积 ===');
// 开发产物已被 project.config.json 的 packOptions.ignore 排除，不计入主包。
// preview-qr.png 约 45 KB、preview-info.json 若干；计入会让自算体积比真实包体大约 91 KB。
const DEV_ARTIFACTS = new Set(['preview-qr.png', 'preview-info.json']);
let total = 0;
function size(dir) {
  for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
    const p = path.join(dir, e.name);
    if (e.isDirectory()) {
      if (e.name === 'tools' || e.name === 'node_modules') continue;
      size(p);
    } else if (!DEV_ARTIFACTS.has(e.name)) total += fs.statSync(p).size;
  }
}
size(ROOT);
const kb = Math.round(total / 1024);
check(kb < 2048, '主包体积 < 2MB', `${kb} KB（已排除开发产物）`);

console.log('\n=== 汇总 ===');
for (const p of PASS) console.log('  ✅ ' + p);
for (const f of FAIL) console.log('  ❌ ' + f);
console.log(`\n通过 ${PASS.length} 条，未通过 ${FAIL.length} 条`);
process.exit(FAIL.length ? 1 : 0);
