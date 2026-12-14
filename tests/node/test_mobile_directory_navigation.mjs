import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import vm from 'node:vm'
const require=createRequire(new URL('../../web/package.json',import.meta.url)),vue=require('vue')
const script=readFileSync(new URL('../../web/src/composables/useMobileDetailNavigation.js',import.meta.url),'utf8').replace(/^import .*\n/gm,'').replace('export function useMobileDetailNavigation','function useMobileDetailNavigation')

test('手机目录在自身滚动和定位滚动后保持打开，外部点击、Esc、切页仍关闭',async()=>{
 const windowEvents=new Map(),documentEvents=new Map(),mounts=[]
 const window={scrollY:0,matchMedia:()=>({matches:true,addEventListener(){},removeEventListener(){}}),addEventListener:(name,fn)=>windowEvents.set(name,fn),removeEventListener(){},scrollTo(){}}
 const document={addEventListener:(name,fn)=>documentEvents.set(name,fn),removeEventListener(){}}
 const ctx=vm.createContext({...vue,window,document,cancelAnimationFrame(){},requestAnimationFrame:fn=>fn(),onMounted:fn=>mounts.push(fn),onActivated(){},onDeactivated(){},onUnmounted(){},MOBILE_READING_TABS:['analysis','formal','points','quick','transcript','motion'],mobileReadingTab:tab=>tab||'analysis'})
 vm.runInContext(script+'\nglobalThis.create=useMobileDetailNavigation',ctx)
 const detail=vue.reactive({activeTab:'analysis',loading:false})
 const nav=ctx.create({detail,videoKey:vue.ref('a'),route:{query:{tab:'analysis'}},contentRef:vue.ref(null),transcriptRef:vue.ref(null),versionIndex:vue.ref(0),rootRef:vue.ref(null)})
 mounts.forEach(fn=>fn());await vue.nextTick()
 nav.directory=true;nav.menu=true;window.scrollY=200
 windowEvents.get('scroll')()
 assert.equal(nav.directory,true);assert.equal(nav.menu,false);assert.equal(nav.compact,true)
 documentEvents.get('pointerdown')({target:{closest:()=>true}})
 assert.equal(nav.directory,true)
 windowEvents.get('scroll')();assert.equal(nav.directory,true)
 documentEvents.get('pointerdown')({target:{closest:()=>false}})
 assert.equal(nav.directory,false)
 nav.directory=true;documentEvents.get('keydown')({key:'Escape'})
 assert.equal(nav.directory,false)
 nav.directory=true;nav.selectTab('formal');assert.equal(nav.directory,false)
})
