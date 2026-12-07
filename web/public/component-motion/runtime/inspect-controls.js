/* Input-only 3D inspection; no timeline writes or animation loop. */
(function(root){
  function createInspect(window, changed) {
    var c=window.HUASHU_CURRENT,T=window.THREE;
    if (!c || !T || !c.renderer || !c.renderer.domElement || !c.camera || !c.scene || !T.Vector3 || !T.Spherical) return null;
    var canvas=c.renderer.domElement,active=false,base=null,yaw=0,pitch=0,zoom=1,drag=null,originalTouch=canvas.style.touchAction,pointers=new Map(),pinch=0;
    function notify(){changed(active);}
    function target(){var s=c.state||{};return new T.Vector3(+s.lx||0,+s.ly||0,+s.lz||0);}
    function render(){if(c.composer && typeof c.composer.render==='function')c.composer.render();else c.renderer.render(c.scene,c.camera);}
    function apply(){if(!active||!base)return;var sphere=new T.Spherical().setFromVector3(base.position.clone().sub(base.target));sphere.theta+=yaw;sphere.phi=Math.max(.12,Math.min(Math.PI-.12,sphere.phi+pitch));sphere.radius=Math.max(.01,sphere.radius*zoom);c.camera.position.copy(base.target).add(new T.Vector3().setFromSpherical(sphere));c.camera.lookAt(base.target);if(c.camera.isOrthographicCamera){c.camera.zoom=Math.max(.35,Math.min(3.5,base.zoom/zoom));c.camera.updateProjectionMatrix();}render();}
    function disable(){active=false;drag=null;pointers.clear();pinch=0;canvas.style.touchAction=originalTouch;if(base){c.camera.position.copy(base.position);c.camera.quaternion.copy(base.quaternion);if(c.camera.isOrthographicCamera){c.camera.zoom=base.zoom;c.camera.updateProjectionMatrix();}render();}base=null;yaw=0;pitch=0;zoom=1;notify();}
    function enable(){if(!base)base={position:c.camera.position.clone(),quaternion:c.camera.quaternion.clone(),zoom:c.camera.zoom||1,target:target()};active=true;canvas.style.touchAction='none';notify();}
    function rotate(dx,dy){if(!active||!Number.isFinite(dx)||!Number.isFinite(dy))return;yaw=(yaw+Math.max(-.5,Math.min(.5,dx)))%(Math.PI*2);pitch=Math.max(-1.2,Math.min(1.2,pitch+Math.max(-.5,Math.min(.5,dy))));apply();}
    function zoomBy(f){if(!active)return;zoom=Math.max(.35,Math.min(3.5,zoom*f));apply();}
    function reset(){if(!active)return;yaw=0;pitch=0;zoom=1;apply();}
    function distance(){var p=Array.from(pointers.values());return p.length<2?0:Math.hypot(p[0].x-p[1].x,p[0].y-p[1].y);}
    canvas.addEventListener('pointerdown',function(e){if(!active)return;pointers.set(e.pointerId,{x:e.clientX,y:e.clientY});drag={x:e.clientX,y:e.clientY};pinch=distance();canvas.setPointerCapture(e.pointerId);e.preventDefault();});
    canvas.addEventListener('pointermove',function(e){if(!active||!pointers.has(e.pointerId))return;pointers.set(e.pointerId,{x:e.clientX,y:e.clientY});var d=distance();if(d&&pinch)zoomBy(pinch/d);else if(drag&&pointers.size===1)rotate((e.clientX-drag.x)*.008,(e.clientY-drag.y)*.006);pinch=d;drag={x:e.clientX,y:e.clientY};e.preventDefault();});
    ['pointerup','pointercancel','lostpointercapture'].forEach(function(n){canvas.addEventListener(n,function(e){pointers.delete(e.pointerId);drag=null;pinch=distance();});});
    canvas.addEventListener('wheel',function(e){if(!active)return;zoomBy(e.deltaY>0?1.1:.9);e.preventDefault();},{passive:false});
    return {enable:enable,disable:disable,rotate:rotate,zoomBy:zoomBy,reset:reset,isActive:function(){return active;}};
  }
root.CMInspect={create:createInspect};
})(window);
