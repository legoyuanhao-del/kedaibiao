import {readFile} from 'node:fs/promises';
import {pathToFileURL} from 'node:url';
export function auditLiterals(source, palette) {
  const result=[];
  // Skip comments; inspect literal strings and numeric Three.js hex colors.
  // Dynamic strings/variables/shaders require real-host QA; this is not a JS proof.
  const tokens=/\/\/[^\n]*|\/\*[\s\S]*?\*\/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|\b0x[\da-f]{6}\b/gi;
  for(const token of source.matchAll(tokens)){
    const text=token[0];if(text.startsWith('//')||text.startsWith('/*'))continue;
    if(/\bctx\s*\.\s*color\s*\(\s*$/.test(source.slice(0,token.index)))continue;
    const colors=text.toLowerCase().startsWith('0x')?[{0:'#'+text.slice(2),index:0}]:[...text.matchAll(/#[\da-f]{6}(?![\da-f])|#[\da-f]{3}(?![\da-f])/gi)];
    for(const color of colors){
      const at=token.index+color.index,before=source.slice(0,at);
      if(/\bctx\s*\.\s*color\s*\(\s*['"`]?\s*$/.test(before))continue;
      const checks=['light','dark'].map(theme=>palette.audit(color[0],theme)).filter(a=>!a.ok);
      if(!checks.length)continue;
      result.push({line:before.split('\n').length,column:at-before.lastIndexOf('\n'),color:color[0],
        themes:checks.map(a=>({...a,suggested:palette.adapt(color[0],a.theme)})),advice:'经 ctx.color(seed, role) 使用；大面积承托面标为 fill。'});
    }
  }
  return result;
}
if(process.argv[1]&&import.meta.url===pathToFileURL(process.argv[1]).href){
  const palette=await import(pathToFileURL(process.argv[3]));
  console.log(JSON.stringify(auditLiterals(await readFile(process.argv[2],'utf8'),palette)));
}
