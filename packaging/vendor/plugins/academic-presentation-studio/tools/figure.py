#!/usr/bin/env python3
"""Render already computed CSV values. No statistics, filtering or modeling."""
import argparse
import csv
import json
import math
from pathlib import Path


def read_rows(path):
    with open(path, encoding='utf-8-sig', newline='') as fh:
        r = csv.DictReader(fh)
        if not r.fieldnames or len(r.fieldnames) != len(set(r.fieldnames)):
            raise ValueError('CSV needs unique headers')
        rows = list(r)
        if not rows or any(None in row or any(v is None for v in row.values()) for row in rows):
            raise ValueError('CSV must be nonempty and rectangular')
        return r.fieldnames, rows


def numbers(rows, name):
    result = [float(r[name]) for r in rows]
    if not all(math.isfinite(x) for x in result):
        raise ValueError('Nonfinite values are unsupported; use an explicitly prepared result')
    return result


# Scientific roles are explicit. Code never infers a clinical category from its label or hue.
_ROLE_COLORS = {
    'favorable': ('#19704F', '#7DD1A3'), 'conditional': ('#9B5511', '#FFC479'),
    'unfavorable': ('#A83042', '#FFA1A8'), 'neutral': ('#4C5962', '#C3CDD3'),
    'low_signal': ('#536B84', '#839CB9'), 'medium_signal': ('#375C8F', '#A9BDF1'),
    'high_signal': ('#233F72', '#D7E2FF'), 'uncertainty': ('#625488', '#CBB8EB'),
}
_SCALES = {
    'susceptibility': {'susceptible':'favorable','increased_exposure':'conditional',
                       'intermediate':'conditional','resistant':'unfavorable'},
    'risk': {'low':'favorable','medium':'conditional','high':'unfavorable'},
    'outcome': {'improved':'favorable','unchanged':'neutral','worsened':'unfavorable'},
    'concern': {'absent':'neutral','borderline':'conditional','present':'unfavorable'},
    'signal': {'weak':'low_signal','moderate':'medium_signal','strong':'high_signal','uncertainty':'uncertainty'},
}


def validate_palettes(profile):
    from re import fullmatch
    palettes = profile.get('scientific_palettes', {})
    if not isinstance(palettes, dict):
        raise ValueError('Scientific palettes must be named dictionaries.')
    for name, palette in palettes.items():
        if (not fullmatch(r'[a-z][a-z0-9_-]*', name) or not isinstance(palette, dict)
                or not isinstance(palette.get('reason'), str) or not palette['reason'].strip()
                or not isinstance(palette.get('colors'), dict) or not palette['colors']):
            raise ValueError('A scientific palette override needs explicit role colors and a domain rationale.')
        colors = palette['colors']
        if any(not fullmatch(r'[a-z][a-z0-9_-]*', role) or not isinstance(color, str)
               or not fullmatch(r'#[0-9A-Fa-f]{6}', color) for role, color in colors.items()):
            raise ValueError('A scientific palette needs named roles and valid RGB values.')
        if name in _SCALES and not set(colors) <= _SCALES[name].keys():
            raise ValueError('An override cannot redefine the scientific roles of a standard palette.')


def semantic_color(profile, palette, role):
    from academic_review import contrast
    validate_palettes(profile)
    background = profile['background']
    custom = profile.get('scientific_palettes', {}).get(palette, {}).get('colors', {})
    standard = _SCALES.get(palette, {}).get(role)
    if not standard and role not in custom:
        raise ValueError(f'Unknown scientific color role: {palette}/{role}.')
    dark = contrast('#FFFFFF', background) > contrast('#000000', background)
    color = custom[role] if role in custom else _ROLE_COLORS[standard][int(dark)]
    if contrast(color, background) < 4.5:
        raise ValueError(f'Scientific color {palette}/{role} lacks contrast against the working background.')
    return color.upper()


def resolve_semantic_style(data, spec, profile, *, scripted=False):
    policy = spec.get('semantics')
    if policy is None:
        return None
    if not isinstance(policy, dict):
        raise ValueError('Declare the scientific palette, source column and role mapping.')
    palette, column, mapping = (policy.get(k) for k in ('palette','column','roles'))
    if (not isinstance(palette,str) or not isinstance(column,str) or not isinstance(mapping,dict)
            or not isinstance(policy.get('convention'),str) or not policy['convention'].strip()):
        raise ValueError('Scientific coloring requires a palette, category column, role mapping and source convention.')
    headers, rows = read_rows(data)
    if column not in headers:
        raise ValueError('The scientific color column is missing from the approved source.')
    keys = set(row[column] for row in rows)
    if keys != set(mapping) or any(not isinstance(v,str) for v in mapping.values()):
        raise ValueError('Map every observed category to exactly one scientific role without inventing categories.')
    if not scripted:
        kind = spec['kind']
        if ((kind in {'bar','interval'} and column != spec['x'])
                or (kind == 'table' and column not in spec['columns'])
                or kind not in {'bar','interval','table'}):
            raise ValueError('Keep the scientific category visible as a bar/interval label or table column. For other visuals use a reviewed R/Python script.')
    colors = {key:semantic_color(profile,palette,role) for key,role in sorted(mapping.items())}
    distinct = {role: colors[key] for key,role in mapping.items()}
    if len(set(distinct.values())) != len(distinct):
        raise ValueError('Different scientific roles in one display need distinguishable colors and visible labels.')
    return {'palette':palette,'column':column,'roles':mapping,'colors':colors,
            'convention':policy['convention'],'background':profile['background'],
            'redundant_encoding':'Source category labels remain visible alongside color.'}


def row_colors(rows, spec, fallback):
    style = spec.get('semantic_style')
    return [style['colors'][row[style['column']]] for row in rows] if style else fallback


def validate_spec(data, spec):
    headers, rows = read_rows(data)
    kind = spec.get('kind')
    if kind not in ('bar','line','scatter','table','interval'):
        raise ValueError('Unsupported visualization type')
    for k in ('width','height'):
        if not 1 <= float(spec[k]) <= 13.334:
            raise ValueError('Physical size outside allowed range')
    if not 150 <= int(spec.get('dpi',200)) <= 600:
        raise ValueError('DPI must be 150-600')
    if kind == 'table':
        cols = spec.get('columns', [])
        if not cols or len(cols) != len(set(cols)) or not set(cols) <= set(headers):
            raise ValueError('Explicit unique table columns required')
        if len(rows) > 24 or len(cols) > 8:
            raise ValueError('Split a dense table before presentation')
    else:
        x,y = spec.get('x'),spec.get('y')
        if x not in headers or y not in headers:
            raise ValueError('Explicit x and y columns required')
        numbers(rows, y)
        if kind == 'interval':
            if len(rows) > 12 or len({r[x] for r in rows}) != len(rows):
                raise ValueError('Interval plot needs distinct categories and at most 12 rows')
            if any(spec.get(k) not in headers for k in ('lower', 'upper', 'display')):
                raise ValueError('Specify prepared lower, upper and display columns')
            limits = spec.get('limits')
            if not isinstance(limits, list) or len(limits) != 2 or not all(
                type(value) in (int, float) and math.isfinite(value) for value in limits
            ) or not limits[0] < limits[1]:
                raise ValueError('Provide explicit, increasing numeric axis limits')
            lo, hi = limits
            vals = [numbers(rows, spec[k]) for k in ('lower', 'y', 'upper')]
            if any(not lo <= lower <= point <= upper <= hi for lower, point, upper in zip(*vals)):
                raise ValueError('Each reported point must lie within its interval and declared axis limits')
        elif kind == 'bar':
            if len(rows) > 20 or len(set(r[x] for r in rows)) != len(rows):
                raise ValueError('Bar plot needs distinct prepared categories; no aggregation')
        else:
            numbers(rows, x)
    return headers,rows


def render_intervals(fig, rows, spec, profile):
    from matplotlib.ticker import PercentFormatter

    axes, value_col = fig.subplots(1, 2, sharey=True, gridspec_kw={'width_ratios': [3.5, 1.25]})
    y = list(range(len(rows)))
    points = numbers(rows, spec['y'])
    lower = numbers(rows, spec['lower'])
    upper = numbers(rows, spec['upper'])
    errors = [[point - low for point, low in zip(points, lower)],
              [high - point for point, high in zip(points, upper)]]
    primary = profile['primary']
    colors = row_colors(rows,spec,[primary]*len(rows))
    if spec.get('semantic_style'):
        for i,color in enumerate(colors):
            axes.errorbar(points[i],i,xerr=[[errors[0][i]],[errors[1][i]]],fmt='o',color=color,
                          markersize=6,elinewidth=1.5,capsize=4,zorder=3)
    else:
        axes.errorbar(points,y,xerr=errors,fmt='o',color=primary,markersize=6,
                      elinewidth=1.5,capsize=4,zorder=3)
    axes.set_yticks(y, [row[spec['x']] for row in rows], fontsize=profile['label_pt'])
    axes.invert_yaxis()
    axes.set_xlim(spec['limits'])
    axes.set_axisbelow(True)
    axes.grid(axis='x', color=profile['grid'], linewidth=.65)
    axes.spines[['top', 'left', 'right']].set_visible(False)
    axes.tick_params(axis='y', length=0, pad=8)
    if spec.get('percent_axis'):
        axes.xaxis.set_major_formatter(PercentFormatter(100))
    axes.set_xlabel(spec.get('x_label', spec['y']))
    value_col.set_axis_off()
    values = [
        value_col.text(.05, index, row[spec['display']], transform=value_col.get_yaxis_transform(),
                       ha='left', va='center', fontsize=profile['label_pt'])
        for index, row in enumerate(rows)
    ]
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    column = value_col.get_window_extent(renderer)
    boxes = [text.get_window_extent(renderer) for text in values]
    if any(box.x0 < column.x0 or box.x1 > column.x1 for box in boxes) or any(
        left.overlaps(right) for left, right in zip(boxes, boxes[1:])
    ):
        raise ValueError('Interval labels do not fit; increase the chart dimensions or shorten labels')
    ticks = [label.get_window_extent(renderer) for label in axes.get_yticklabels()]
    if any(left.overlaps(right) for left, right in zip(ticks, ticks[1:])):
        raise ValueError('Interval category labels overlap; use a taller chart')


def render(data, spec, profile, output):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib import font_manager
    _,rows = validate_spec(data,spec)
    font = profile['font']
    font_manager.findfont(font_manager.FontProperties(family=font),fallback_to_default=False)
    bg,fg = profile['background'],profile['foreground']
    primary = profile['primary']
    with plt.rc_context({'font.family':font,'font.size':profile['body_pt'],
        'axes.labelsize':profile['label_pt'],'xtick.labelsize':profile['tick_pt'],
        'ytick.labelsize':profile['tick_pt'],'legend.fontsize':profile['tick_pt'],
        'axes.edgecolor':fg,'axes.labelcolor':fg,'text.color':fg,'xtick.color':fg,
        'ytick.color':fg,'figure.facecolor':bg,'axes.facecolor':bg,'savefig.facecolor':bg}):
        kind = spec['kind']
        if kind == 'interval':
            fig = plt.figure(figsize=(spec['width'], spec['height']), layout='constrained')
            render_intervals(fig, rows, spec, profile)
            fig.savefig(output, dpi=spec.get('dpi', 200), format='png')
            plt.close(fig)
            return
        fig,ax = plt.subplots(figsize=(spec['width'],spec['height']),layout='constrained')
        if kind=='table':
            ax.set_axis_off()
            cols=spec['columns']; values=[[r[c] for c in cols] for r in rows]
            tab=ax.table(cellText=values,colLabels=cols,cellLoc='left',colLoc='left',bbox=[0.015,0.03,0.97,0.94])
            tab.auto_set_font_size(False);tab.set_fontsize(profile['label_pt'])
            fig.canvas.draw()
            semantic = spec.get('semantic_style')
            colors = row_colors(rows,spec,[fg]*len(rows))
            for (i,j),cell in tab.get_celld().items():
                cell.set_facecolor(bg);cell.set_edgecolor(profile['grid']);cell.set_linewidth(0.45)
                cell.visible_edges='horizontal'; cell.PAD=.06
                cell.get_text().set_color(fg)
                if i and semantic and cols[j]==semantic['column']:
                    cell.get_text().set_color(colors[i-1]);cell.get_text().set_fontweight('bold')
                if i==0:
                    cell.get_text().set_fontweight('bold');cell.get_text().set_color(primary)
                    cell.set_edgecolor(primary);cell.set_linewidth(1.2)
            fig.canvas.draw()
            renderer=fig.canvas.get_renderer()
            for cell in tab.get_celld().values():
                cb=cell.get_window_extent(renderer);tb=cell.get_text().get_window_extent(renderer)
                if tb.width > cb.width*.90 or tb.height > cb.height*.92:
                    raise ValueError('Table cell text too large; increase dimensions or split table')
        else:
            x,y=spec['x'],spec['y']; yy=numbers(rows,y)
            ax.spines[['top','right']].set_visible(False)
            ax.set_axisbelow(True);ax.grid(axis='y',color=profile['grid'],linewidth=.65)
            if kind=='bar':
                xx=[r[x] for r in rows]; colors=row_colors(rows,spec,[profile.get('group_colors',{}).get(k,primary) for k in xx])
                ax.bar(xx,yy,color=colors,width=.62)
                ax.axhline(0,color=fg,linewidth=.8)
            elif kind=='line':
                ax.plot(numbers(rows,x),yy,color=primary,linewidth=2,marker='o',markersize=4)
            else:
                ax.scatter(numbers(rows,x),yy,color=primary,s=34)
            ax.set_xlabel(spec.get('x_label',x));ax.set_ylabel(spec.get('y_label',y))
        fig.savefig(output,dpi=spec.get('dpi',200),format='png')
        plt.close(fig)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--data',required=True);p.add_argument('--spec',required=True);p.add_argument('--profile',required=True);p.add_argument('--out',required=True)
    a=p.parse_args();render(a.data,json.loads(Path(a.spec).read_text()),json.loads(Path(a.profile).read_text()),a.out)
