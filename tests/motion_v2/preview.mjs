// Loopback-only QA host: production DynamicMotionFrame + original CSP player.
import {createServer} from '../../web/node_modules/vite/dist/node/index.js';
import vue from '../../web/node_modules/@vitejs/plugin-vue/dist/index.mjs';
import {readFile} from 'node:fs/promises';
import {fileURLToPath} from 'node:url';
import path from 'node:path';
const root=fileURLToPath(new URL('../..',import.meta.url));
const fixture=process.argv[2],port=Number(process.argv[3]||8842);
if(!fixture||!path.isAbsolute(fixture))throw Error('absolute fixture path required');
const entries=JSON.parse(await readFile(path.join(fixture,'entries.json'),'utf8'));
const players=JSON.parse(await readFile(path.join(fixture,'players.json'),'utf8'));
const mime={'.js':'text/javascript','.html':'text/html','.css':'text/css','.json':'application/json','.woff':'font/woff','.txt':'text/plain'};
let server;
const fixturePlugin={name:'isolated-motion-v2',configureServer(s){s.middlewares.use(async(req,res,next)=>{
  if(!['GET','HEAD'].includes(req.method)){res.writeHead(405);res.end();return;}
  const u=new URL(req.url,`http://127.0.0.1:${port}`);
  if(u.pathname.startsWith('/api/')){
    for(const entry of Object.values(entries)){
      if(u.pathname===entry.playerPath){const p=players[entry.artifactId];res.writeHead(200,{'Content-Type':'text/html',...p.headers});res.end(p.html);return;}
      const prefix='/api/motion-assets/'+entry.artifactId+'/';
      if(u.pathname.startsWith(prefix)){
        const name=decodeURIComponent(u.pathname.slice(prefix.length));
        if(!Object.hasOwn(players[entry.artifactId].files,name)){res.writeHead(404);res.end();return;}
        const bytes=await readFile(path.join(entry.assembled,name));res.writeHead(200,{'Content-Type':mime[path.extname(name)]||'application/octet-stream',...players[entry.artifactId].assetHeaders});res.end(bytes);return;
      }
    }
    res.writeHead(404);res.end();return;
  }
  if(u.pathname==='/__motion_v2/'){
    const dimension=u.searchParams.get('dimension')==='3d'?'3d':'2d';
    const entry={...entries[dimension]};delete entry.assembled;
    const width=Math.max(320,Math.min(1200,Number(u.searchParams.get('width')||1120)));
    const height=Math.max(500,Math.min(900,Number(u.searchParams.get('height')||660)));
    const mode=u.searchParams.get('mode')==='plugin'?'plugin':'full';
    const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>公共框架 v2 隔离验收</title><style>html,body{margin:0;background:#dfe5e1;font-family:sans-serif}#app{width:${width}px}#tools{height:32px;display:flex;align-items:center;gap:10px}#host{height:${height}px;width:${width}px}.dynamic-motion{border:0!important}</style><div id="app"></div><script type="module">
import {createApp,ref} from 'vue/dist/vue.esm-bundler.js';import Host from '/src/components/analysis/DynamicMotionFrame.vue';
window.v2Evidence=[];window.addEventListener('message',e=>{if(e.data?.v2FixtureEvidence){window.v2Latest=e.data;window.v2Evidence.push(e.data);if(window.v2Evidence.length>300)window.v2Evidence.shift();}});
const entry=${JSON.stringify(entry)};
createApp({components:{Host},setup(){const host=ref(),display=ref({});return {host,display,entry,theme(){host.value.toggleTheme()}};},template:'<div id="tools"><button @click="theme" :disabled="!display.canTheme">明暗</button><span>隔离合成 ${dimension} · ${width}px · ${mode}</span></div><div id="host"><Host ref="host" :entry="entry" source-key="v2-${dimension}" mode="${mode}" @display-state="display=$event" /></div>'}).mount('#app');
</script>`;
    res.setHeader('Content-Type','text/html');res.end(await s.transformIndexHtml(req.url,html));return;
  }
  next();
});}};
server=await createServer({root:path.join(root,'web'),configFile:false,plugins:[vue(),fixturePlugin],resolve:{alias:{'@':path.join(root,'web/src')}},server:{host:'127.0.0.1',port,strictPort:true},cacheDir:path.join(fixture,'vite-cache')});
await server.listen();console.log(JSON.stringify({port,pid:process.pid,fixture}));
for(const signal of ['SIGINT','SIGTERM'])process.on(signal,async()=>{await server.close();process.exit(0);});
