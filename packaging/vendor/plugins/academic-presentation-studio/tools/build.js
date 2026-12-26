'use strict';
const fs = require('fs');
const pptxgen = require('pptxgenjs');

function italicRuns(block) {
  const phrases = [...(block.italics || [])].sort((a, b) => b.length - a.length);
  if (!phrases.length) return block.text;
  const escaped = phrases.map(phrase => phrase.replace(/[.*+?^\${}()|[\]\\]/g, '\\$&'));
  const pattern = new RegExp('(' + escaped.join('|') + ')', 'g');
  return block.text.split(pattern).filter(Boolean).map(text => ({
    text, options: { italic: phrases.includes(text) }
  }));
}

function addAnnotation(slide, pptx, note, profile, language) {
  const name = ['APS', 'annotation', note.asset, note.version, note.id, note.kind].join(':');
  const line = { color: note.color, width: 2 };
  if (note.kind === 'callout') {
    slide.addText(note.label, {
      ...note.box, margin: 0, fontFace: profile.font, fontSize: profile.caption_pt,
      color: note.color, bold: true, lang: language, objectName: name
    });
  } else if (note.kind === 'inset') {
    const [x, y, w, h] = note.region;
    const { x: left, y: top, w: width, h: height } = note.box;
    slide.addImage({
      path: note.path, x: left, y: top, w: width / w, h: height / h,
      sizing: { type: 'crop', x: x * width / w, y: y * height / h, w: width, h: height },
      altText: note.label, objectName: name
    });
  } else {
    const shape = { ellipse: pptx.ShapeType.ellipse, arrow: pptx.ShapeType.line, outline: pptx.ShapeType.rect }[note.kind];
    const style = note.kind === 'arrow' ? { ...line, endArrowType: 'triangle' } : line;
    slide.addShape(shape, { ...note.anchor, line: style, objectName: name });
  }
}

async function run() {
  const [specFile, out] = process.argv.slice(2);
  if (!specFile || !out) throw Error('spec and output required');
  const spec = JSON.parse(fs.readFileSync(specFile, 'utf8'));
  const p = spec.profile;
  const pptx = new pptxgen();
  if (spec.canvas) {
    pptx.defineLayout({ name: 'APS Approved Canvas', width: spec.canvas[0], height: spec.canvas[1] });
    pptx.layout = 'APS Approved Canvas';
  } else pptx.layout = 'LAYOUT_WIDE';
  pptx.author = 'Academic Presentation Studio';
  pptx.subject = 'Academic presentation from existing results';
  pptx.lang = spec.language;
  pptx.theme = { headFontFace: p.font, bodyFontFace: p.font, lang: spec.language };
  const hex = c => c.replace(/^#/, '');
  const helpers = process.env.APS_SLIDE_HELPERS ? require(process.env.APS_SLIDE_HELPERS) : null;

  const titleLayouts = new Map();
  for (const slide of spec.slides) {
    const title = slide.blocks.find(block => block.type === 'text' && block.role === 'title');
    let layout;
    if (title) {
      const { x, y, w, h } = title;
      const key = JSON.stringify([x, y, w, h, title.align || 'left', title.bold ?? true]);
      if (!titleLayouts.has(key)) {
        layout = 'APS Title ' + (titleLayouts.size + 1);
        pptx.defineSlideMaster({
          title: layout,
          objects: [{ placeholder: { options: {
            name: 'apsTitle', type: 'title', x, y, w, h,
            margin: 0, valign: 'mid', align: title.align || 'left', bold: title.bold ?? true,
            fontFace: p.font, fontSize: p.title_pt, color: hex(p.primary), lang: spec.language,
            objectName: 'APS:text:title'
          } } }]
        });
        titleLayouts.set(key, layout);
      } else {
        layout = titleLayouts.get(key);
      }
    }
    const sl = layout ? pptx.addSlide({ masterName: layout }) : pptx.addSlide();
    sl.background = { color: hex(p.background) };
    for (const block of slide.blocks) {
      const { x, y, w, h } = block;
      if (block.type === 'text') {
        const role = block.role || 'body';
        const headingStyle = role === 'title' || role === 'statistic';
        const pt = headingStyle ? p.title_pt : p[role + '_pt'];
        sl.addText(italicRuns(block), {
          placeholder: block === title ? 'apsTitle' : undefined,
          x, y, w, h, fontFace: p.font, fontSize: pt,
          color: hex(block.content_color || (headingStyle ? p.primary : p.foreground)),
          bold: block.bold ?? headingStyle, align: block.align || 'left', valign: 'mid',
          lang: spec.language, margin: 0, breakLine: false, objectName: 'APS:text:' + role
        });
      } else if (block.type === 'asset') {
        sl.addImage({
          path: block.path, x, y, w, h,
          altText: block.alt || ('Scientific asset ' + block.id + ' ' + block.version + '; SHA-256 ' + block.sha256),
          objectName: 'APS:asset:' + block.id + ':' + block.version
        });
      } else {
        throw Error('Unsupported block');
      }
    }
    for (const note of slide.annotations || []) addAnnotation(sl, pptx, note, p, spec.language);
    if (slide.notes) sl.addNotes(slide.notes);
    if (helpers) {
      helpers.warnIfSlideHasOverlaps(sl, pptx);
      helpers.warnIfSlideElementsOutOfBounds(sl, pptx);
    }
  }
  await pptx.writeFile({ fileName: out });
}

run().catch(error => {
  console.error(error.message);
  process.exit(1);
});
