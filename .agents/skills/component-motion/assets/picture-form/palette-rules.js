// Public palette v2. Safe graphic seeds stay exact; neutral dark fill uses the slate skin.
  const clamp = (v, a, b) => Math.min(b, Math.max(a, v));

  function hex2rgb(hex) {
    let h = String(hex).replace('#', '').trim();
    if (h.length === 3) h = h.split('').map(c => c + c).join('');
    return { r: parseInt(h.slice(0, 2), 16), g: parseInt(h.slice(2, 4), 16), b: parseInt(h.slice(4, 6), 16) };
  }
  function rgb2hex({ r, g, b }) {
    return '#' + [r, g, b].map(v => clamp(Math.round(v), 0, 255).toString(16).padStart(2, '0')).join('');
  }

  /* WCAG 相对亮度 */
  function luminance(hex) {
    const { r, g, b } = hex2rgb(hex);
    const f = v => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
  }
  /* WCAG 对比度 1:1 ~ 21:1 */
  function contrast(a, b) {
    const la = luminance(a), lb = luminance(b);
    return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
  }

  function rgb2hsl({ r, g, b }) {
    r /= 255; g /= 255; b /= 255;
    const mx = Math.max(r, g, b), mn = Math.min(r, g, b), d = mx - mn;
    let h = 0, s = 0, l = (mx + mn) / 2;
    if (d) {
      s = l > 0.5 ? d / (2 - mx - mn) : d / (mx + mn);
      h = mx === r ? ((g - b) / d + (g < b ? 6 : 0)) : mx === g ? ((b - r) / d + 2) : ((r - g) / d + 4);
      h /= 6;
    }
    return { h, s, l };
  }
  function hsl2rgb({ h, s, l }) {
    const q = l < 0.5 ? l * (1 + s) : l + s - l * s, p = 2 * l - q;
    const f = t => { t = (t + 1) % 1; return t < 1 / 6 ? p + (q - p) * 6 * t : t < 1 / 2 ? q : t < 2 / 3 ? p + (q - p) * (2 / 3 - t) * 6 : p; };
    return { r: f(h + 1 / 3) * 255, g: f(h) * 255, b: f(h - 1 / 3) * 255 };
  }


export const THEMES = Object.freeze({
  light: {bg:'#EFECE2', title:'#283C36', step:'#456E61', body:'#34443d', muted:'#536257',
    lightLevels:{ambient:.55,dir:.62,hemi:.30}},
  dark: {bg:'#1c242c', title:'#e8eef2', step:'#90cdb7', body:'#cbd5dc', muted:'#a9b8b0',
    lightLevels:{ambient:.50,dir:.90,hemi:.32}}
});
for(const config of Object.values(THEMES)){Object.freeze(config.lightLevels);Object.freeze(config);}
export function audit(hex, theme='light', role='graphic') {
  if (!/^#(?:[0-9a-f]{3}|[0-9a-f]{6})$/i.test(hex)) throw Error('invalid hex color');
  const cfg=THEMES[theme]; if(!cfg)throw Error('unknown skin');
  if(!['graphic','text','fill'].includes(role))throw Error('unknown color role');
  const ratio=contrast(hex,cfg.bg), lum=luminance(hex), min=role==='text'?4.5:role==='fill'?1.45:2.2;
  const forbidden=role!=='fill' && (luminance(cfg.bg)<.5?lum<.08:lum>.78);
  const ok=role==='fill'?Math.abs(ratio-1.45)<.03:ratio>=min&&!forbidden;
  return {theme,role,color:hex,bg:cfg.bg,ratio,min,forbidden,ok};
}
const colorCache=new Map();
export function adapt(hex, theme='light', role='graphic') {
  const key=JSON.stringify([hex,theme,role]);
  if(colorCache.has(key))return colorCache.get(key);
  const check=audit(hex,theme,role);
  if(check.ok)return hex; // Safe seed bytes are deliberately unchanged.
  let c=rgb2hsl(hex2rgb(hex));
  // A light paper/card is an abstract surface, not a brown object under dim lighting.
  if(theme==='dark'&&role==='fill'&&luminance(hex)>.55&&(c.s<.45||c.l>.8)){
    const base=rgb2hsl(hex2rgb(THEMES.dark.bg));c={...base,s:.22};
  }
  const targetRatio=theme==='dark'&&role==='graphic'?3.2:check.min;
  let best=null,error=Infinity;
  for(let i=0;i<=2000;i++){
    const l=i/2000,candidate=rgb2hex(hsl2rgb({...c,l}));
    const a=audit(candidate,theme,role);
    const score=role==='fill'?Math.abs(a.ratio-1.45):a.ok&&a.ratio>=targetRatio?Math.abs(l-c.l):Infinity;
    if(score<error){error=score;best=candidate;}
  }
  if(!best)throw Error('no safe luminance for seed');
  if(colorCache.size>=1024)colorCache.clear();
  colorCache.set(key,best);return best;
}
export function skin(theme='light'){const value=THEMES[theme];if(!value)throw Error('unknown skin');return value;}
export {luminance,contrast,rgb2hsl,hsl2rgb,hex2rgb,rgb2hex};
