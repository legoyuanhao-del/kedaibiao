import * as THREE from '../../vendor/three.module.min.js';
export function createScene(ctx){
  const renderer=new THREE.WebGLRenderer({antialias:true,alpha:true,preserveDrawingBuffer:true});renderer.setPixelRatio(Math.min(devicePixelRatio,2));ctx.host.append(renderer.domElement);
  renderer.domElement.setAttribute('aria-label','立体收件核验模型');
  const world=new THREE.Scene(),camera=new THREE.PerspectiveCamera(38,1,.1,100);
  const group=new THREE.Group();world.add(group);
  const materials=[new THREE.MeshStandardMaterial({roughness:.65}),new THREE.MeshStandardMaterial({roughness:.55}),new THREE.MeshStandardMaterial({roughness:.8})];
  const box=new THREE.Mesh(new THREE.BoxGeometry(.9,.9,.9),materials[0]);box.position.set(-.85,.65,0);group.add(box);
  const ball=new THREE.Mesh(new THREE.SphereGeometry(.48,32,20),materials[1]);ball.position.set(.85,.65,0);group.add(ball);
  const base=new THREE.Mesh(new THREE.CylinderGeometry(1.7,1.7,.15,48),materials[2]);base.position.y=-.05;group.add(base);
  const ambient=new THREE.AmbientLight(0xffffff),dir=new THREE.DirectionalLight(0xffffff),hemi=new THREE.HemisphereLight(0xffffff,0x777777);dir.position.set(3,5,4);world.add(ambient,dir,hemi);
  let yaw=.15,pitch=.55,distance=6,time=0,width=600,height=400;
  renderer.setClearColor(0x000000,0);

  function report(extra={}){const root=ctx.host.closest('.picture-form');const rect=e=>{const r=e.getBoundingClientRect();return {x:r.x,y:r.y,width:r.width,height:r.height,scrollWidth:e.scrollWidth,scrollHeight:e.scrollHeight,fontSize:getComputedStyle(e).fontSize};};window.top.postMessage({v2FixtureEvidence:true,theme:ctx.theme,mode:ctx.mode,canvas:rect(ctx.host),safeRect:ctx.safeRect,viewport:ctx.viewport,groups:Object.fromEntries([...root.querySelectorAll('.picture-title,.picture-step,.picture-explanation,.picture-note')].map(e=>[e.className,{...rect(e),hidden:e.hidden,zIndex:getComputedStyle(e).zIndex,pointerEvents:getComputedStyle(e).pointerEvents}])),frame:{width:innerWidth,height:innerHeight},slots:[...root.querySelectorAll('[data-content-slot]')].map(e=>({role:e.dataset.contentSlot,hidden:e.hidden,text:e.textContent,...rect(e)})),...extra},'*');}
  function draw(){
    const safe=ctx.safeRect,fittedDistance=distance*height/Math.max(1,safe.height);
    camera.position.set(Math.sin(yaw)*Math.cos(pitch)*fittedDistance,Math.sin(pitch)*fittedDistance,Math.cos(yaw)*Math.cos(pitch)*fittedDistance);camera.lookAt(0,.3,0);
    camera.updateProjectionMatrix();camera.projectionMatrix.elements[8]=1-2*(safe.x+safe.width/2)/width;camera.projectionMatrix.elements[9]=2*(safe.y+safe.height/2)/height-1;
    renderer.render(world,camera);
    const points=[];for(const object of group.children){object.geometry.computeBoundingBox();const b=object.geometry.boundingBox;for(const x of [b.min.x,b.max.x])for(const y of [b.min.y,b.max.y])for(const z of [b.min.z,b.max.z]){const v=new THREE.Vector3(x,y,z).applyMatrix4(object.matrixWorld).project(camera);points.push({x:(v.x+1)*width/2,y:(1-v.y)*height/2});}}
    const bounds={x:Math.min(...points.map(p=>p.x)),y:Math.min(...points.map(p=>p.y)),right:Math.max(...points.map(p=>p.x)),bottom:Math.max(...points.map(p=>p.y))};
    // Synthetic QA only: measure actual nontransparent WebGL pixels, including text areas.
    const gl=renderer.getContext(),pw=gl.drawingBufferWidth,ph=gl.drawingBufferHeight,pixels=new Uint8Array(pw*ph*4);gl.readPixels(0,0,pw,ph,gl.RGBA,gl.UNSIGNED_BYTE,pixels);
    let outside=0,opaque=0;const covered={};const root=ctx.host.closest('.picture-form'),origin=ctx.host.getBoundingClientRect();
    const areas=[...root.querySelectorAll('.picture-step,.picture-explanation,.picture-title')].filter(e=>!e.hidden).map(e=>{const r=e.getBoundingClientRect();covered[e.className]=0;return {name:e.className,x:r.x-origin.x,y:r.y-origin.y,right:r.right-origin.x,bottom:r.bottom-origin.y};});
    for(let y=0;y<ph;y+=3)for(let x=0;x<pw;x+=3){if(pixels[(y*pw+x)*4+3]<128)continue;opaque++;const px=x*width/pw,py=height-y*height/ph;if(px<safe.x||px>safe.x+safe.width||py<safe.y||py>safe.y+safe.height)outside++;for(const r of areas)if(px>=r.x&&px<=r.right&&py>=r.y&&py<=r.bottom)covered[r.name]++;}
    report({time,yaw,pitch,distance,colors:materials.map(m=>m.color.getHexString()),lights:[ambient.intensity,dir.intensity,hemi.intensity],bounds,opaque,outside,covered,alpha:gl.getContextAttributes().alpha,background:world.background});
  }
  function reset(){yaw=.15;pitch=.55;distance=6;draw();}
  return {prepareFrame(t){time=t;box.rotation.y=Math.min(1,time/1.2)*.7;draw();},resize(w,h){width=w;height=h;renderer.setSize(w,h);camera.aspect=w/h;camera.updateProjectionMatrix();draw();},
    setTheme(){materials[0].color.set(ctx.color('#BF633E'));materials[1].color.set(ctx.color('#153d45'));materials[2].color.set(ctx.color('#CFC5A6','fill'));ambient.intensity=ctx.lights.ambient;dir.intensity=ctx.lights.dir;hemi.intensity=ctx.lights.hemi;draw();},
    rotate(dx,dy){yaw+=dx;pitch=Math.max(-.7,Math.min(1.3,pitch+dy));draw();},zoom(f){distance=Math.max(1.2,Math.min(12,distance*f));draw();},reset};
}
