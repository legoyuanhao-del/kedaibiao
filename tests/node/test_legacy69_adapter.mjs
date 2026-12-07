// Pure camera contract regression. Actual rendering is independently checked in ego.
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import vm from 'node:vm'
import * as THREE from '../../web/public/component-motion/vendor/three.module.min.js'
const camera=new THREE.PerspectiveCamera(45,1,1,1000),director=new THREE.Vector3(4,3,5)
camera.position.copy(director);camera.lookAt(0,0,0)
let inputs=0,pauses=0,draws=0
const element=()=>({style:{},dataset:{},append(){},addEventListener(){inputs++}})
const scene={camera,scene:{},state:{lx:0,ly:0,lz:0},renderer:{domElement:element(),render(){}},timeline:{pause(){pauses++}},draw(){draws++;camera.position.copy(director);camera.lookAt(0,0,0)}}
const doc={fonts:{ready:Promise.resolve()},createElement:element,head:{append(){}},querySelector:element}
const context={THREE,document:doc,cmJ28Config:{width:1120,height:720,steps:[{start:0,motionEnd:4}]},HUASHU_SCENES:{69:{build:()=>scene}},HUASHU_DATA:{69:{}},gsap:{},OM:{},CM3:{}}
context.window=context
vm.createContext(context)
vm.runInContext(readFileSync(new URL('../../web/public/component-motion/runtime/inspect-controls.js',import.meta.url),'utf8'),context)
const source=readFileSync(new URL('../../scripts/motion_content_examples/legacy69-scene.js',import.meta.url),'utf8')
await vm.runInContext('(async()=>{'+source.slice(source.indexOf('const config=')).replace('export default {','window.adapter={')+'})()',context)
const a=context.adapter;a.prepareFrame(4,0)
a.rotate(.1,.1);const changed=camera.position.clone();assert.ok(changed.distanceTo(director)>.1)
a.prepareFrame(4,0);assert.ok(camera.position.distanceTo(changed)<1e-10)
a.zoom(.9);const zoomed=camera.position.clone();a.prepareFrame(4,0);assert.ok(camera.position.distanceTo(zoomed)<1e-10)
a.resize(600,400);assert.ok(camera.position.distanceTo(zoomed)<1e-10)
a.reset();assert.ok(camera.position.distanceTo(director)<1e-10)
a.rotate(.1,0);a.prepareFrame(0,0);assert.ok(camera.position.distanceTo(director)<1e-10)
assert.equal(inputs,0);assert.equal(pauses,2);assert.equal(draws,2)
console.log('adapter: same-frame rotate/zoom, resize preserve camera; reset/replay restore; runtime alone owns input')
