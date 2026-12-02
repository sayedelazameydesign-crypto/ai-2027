import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';

const testDir = path.dirname(fileURLToPath(import.meta.url));
const uiRoot = path.resolve(testDir, '..');
const srcDir = path.join(uiRoot, 'src');

function transpileTsModule(tsFilePath, replacements = []) {
  let source = fs.readFileSync(tsFilePath, 'utf8');
  for (const [pattern, replacement] of replacements) {
    source = source.replace(pattern, replacement);
  }
  const transpiled = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.ES2022,
      target: ts.ScriptTarget.ES2022,
    },
  });
  return import(`data:text/javascript;base64,${Buffer.from(transpiled.outputText).toString('base64')}`);
}

const tokensModule = await transpileTsModule(path.join(srcDir, 'tokens.ts'));

const inlineCapabilitiesShim = `
const isHonestNoAction = (status) => status === 'planned' || status === 'unavailable' || status === 'blocked';
`;

const commandsModule = await transpileTsModule(path.join(srcDir, 'composerCommands.ts'), [
  [/import\s+\{[^}]+\}\s+from\s+'\.\/capabilities';/, inlineCapabilitiesShim],
]);

test('spatial dark tokens match Manus 2.0 surface palette (#191919 / #141414 / #222222)', () => {
  const { SPATIAL_TOKENS } = tokensModule;
  assert.equal(SPATIAL_TOKENS.colors.canvas, '#191919');
  assert.equal(SPATIAL_TOKENS.colors.sidebar, '#141414');
  assert.equal(SPATIAL_TOKENS.colors.card, '#222222');
  assert.equal(SPATIAL_TOKENS.colors.borderSubtle, 'rgba(255, 255, 255, 0.08)');
  assert.match(SPATIAL_TOKENS.fonts.serifHero, /serif/i);
  assert.match(SPATIAL_TOKENS.fonts.monoCode, /monospace/i);

  const css = fs.readFileSync(path.join(srcDir, 'styles.css'), 'utf8');
  assert.match(css, /--canvas:\s*#191919;/);
  assert.match(css, /--sidebar-bg:\s*#141414;/);
  assert.match(css, /--surface:\s*#222222;/);
  assert.match(css, /\.spatial-shell\s*\{[^}]*grid-template-columns:\s*280px minmax\(0,\s*1fr\);/);
  assert.match(css, /\.manus-hero-stage\s*\{[^}]*width:\s*min\(760px,\s*100%\);/);
  assert.match(css, /\.manus-quick-cards\s*\{[^}]*grid-template-columns:\s*repeat\(5,\s*minmax\(0,\s*1fr\)\);/);
  assert.match(css, /\.manus-hero-dock\s*\{/);
  assert.match(css, /\.spatial-task-title[\s\S]*?unicode-bidi:\s*plaintext;/);
});

test('5 hero quick-action cards enforce honesty for planned capabilities (slides & video)', () => {
  const { HERO_QUICK_CARDS, resolveQuickCardSelection } = commandsModule;
  assert.deepEqual(
    HERO_QUICK_CARDS.map((c) => c.id),
    ['website', 'slides', 'research', 'video', 'explore'],
  );

  for (const card of HERO_QUICK_CARDS) {
    if (card.status === 'planned' || card.status === 'unavailable' || card.status === 'blocked') {
      assert.equal(card.prompt_en, null, `${card.id} must not expose a live prompt when ${card.status}`);
      assert.equal(card.prompt_ar, null, `${card.id} must not expose an Arabic live prompt when ${card.status}`);
      const enRes = resolveQuickCardSelection(card, 'en');
      const arRes = resolveQuickCardSelection(card, 'ar');
      assert.equal(enRes.kind, 'planned-notice');
      assert.equal(arRes.kind, 'planned-notice');
      assert.match(enRes.message, /Planned/i);
    }
  }

  const researchCard = HERO_QUICK_CARDS.find((c) => c.id === 'research');
  const researchRes = resolveQuickCardSelection(researchCard, 'ar');
  assert.equal(researchRes.kind, 'prompt');
  assert.ok(researchRes.text.length > 10);

  const exploreCard = HERO_QUICK_CARDS.find((c) => c.id === 'explore');
  assert.deepEqual(resolveQuickCardSelection(exploreCard, 'en'), { kind: 'explore' });
});

test('slash command parser triggers only on leading /command tokens and supports AR/EN filtering', () => {
  const { extractSlashQuery, filterSlashCommands } = commandsModule;
  assert.equal(extractSlashQuery('/'), '');
  assert.equal(extractSlashQuery('  /re'), 're');
  assert.equal(extractSlashQuery('/research now'), null);
  assert.equal(extractSlashQuery('Check /etc/hosts in sandbox'), null);

  const all = filterSlashCommands('');
  assert.ok(all.length >= 5);

  const researchMatches = filterSlashCommands('res');
  assert.equal(researchMatches[0]?.trigger, '/research');

  const arabicMatches = filterSlashCommands('موافقات');
  assert.equal(arabicMatches[0]?.trigger, '/approvals');
});

test('input & approval sanitizers strip control and bidi-override characters while preserving RTL/LTR text', () => {
  const { sanitizeTaskInput, formatApprovalNote } = commandsModule;
  const mixed = 'فحص نظام\u0000 ai-2027 \u202Eعلى GitHub\nسطر ثانٍ';
  const cleaned = sanitizeTaskInput(mixed);
  assert.equal(cleaned, 'فحص نظام ai-2027 على GitHub\nسطر ثانٍ');
  assert.ok(!cleaned.includes('\u0000'));
  assert.ok(!cleaned.includes('\u202E'));

  assert.equal(formatApprovalNote('   \u2066   '), 'Reviewed in CeliaPro workspace UI');
  assert.equal(formatApprovalNote('موافقة بعد فحص SHA-256'), 'موافقة بعد فحص SHA-256');
});

test('workspace source enforces XSS-safe plain text rendering, dir="auto", and explicit ApprovalGateModal', () => {
  const sourceFiles = fs
    .readdirSync(srcDir)
    .filter((file) => file.endsWith('.ts') || file.endsWith('.tsx'));

  for (const file of sourceFiles) {
    const content = fs.readFileSync(path.join(srcDir, file), 'utf8');
    assert.ok(
      !content.includes('dangerouslySetInnerHTML'),
      `${file} must never use dangerouslySetInnerHTML`,
    );
    assert.ok(!/\beval\s*\(/.test(content), `${file} must never use eval()`);
    assert.ok(!content.includes('window.confirm('), `${file} must use explicit modal gate instead of window.confirm`);
  }

  const appSource = fs.readFileSync(path.join(srcDir, 'App.tsx'), 'utf8');
  const studioSource = fs.readFileSync(path.join(srcDir, 'StudioWorkspace.tsx'), 'utf8');
  const modalSource = fs.readFileSync(path.join(srcDir, 'ApprovalGateModal.tsx'), 'utf8');

  assert.match(appSource, /className="spatial-task-title"\s+dir="auto"/);
  assert.match(appSource, /sessionSelection/);
  assert.match(appSource, /modePickerRef/);
  assert.match(studioSource, /<ApprovalGateModal/);
  assert.match(studioSource, /<PromptComposer/);
  assert.match(studioSource, /<pre dir="auto">/);
  assert.match(modalSource, /aria-modal="true"/);
  assert.match(modalSource, /request_sha256/);
});
