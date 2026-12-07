/* 成品浏览：每步播放完毕后的独立用户观察层。
 * 不改 GSAP 时间线；只在用户输入时渲染；翻页/seek 由播放器恢复导演机位。 */
(function(w){
  'use strict';
  function create(win,onChange){
    var current=win&&win.HUASHU_CURRENT,T=win&&win.THREE;
    if(!current||!T||!current.renderer||!current.camera||!current.scene)return null;
    var canvas=current.renderer.domElement,active=false,destroyed=false,base=null;
    var yaw=0,pitch=0,zoom=1,drag=null,listeners=[];
    function listen(target,type,fn,opt){target.addEventListener(type,fn,opt);listeners.push([target,type,fn,opt])}
    function notify(){if(onChange)onChange({enabled:active,yaw:yaw,pitch:pitch,zoom:zoom})}
    function targetPoint(){
      var s=current.state||{};
      return new T.Vector3(+s.lx||0,+s.ly||0,+s.lz||0);
    }
    function capture(){
      base={position:current.camera.position.clone(),quaternion:current.camera.quaternion.clone(),zoom:current.camera.zoom||1,target:targetPoint()};
      yaw=0;pitch=0;zoom=1;
    }
    function apply(){
      if(!active||!base)return;
      var offset=base.position.clone().sub(base.target),sphere=new T.Spherical().setFromVector3(offset);
      sphere.theta+=yaw;sphere.phi=Math.max(.12,Math.min(Math.PI-.12,sphere.phi+pitch));sphere.radius=Math.max(.01,sphere.radius*zoom);
      current.camera.position.copy(base.target).add(new T.Vector3().setFromSpherical(sphere));current.camera.lookAt(base.target);
      if(current.camera.isOrthographicCamera){current.camera.zoom=Math.max(.35,Math.min(3.5,base.zoom*zoom));current.camera.updateProjectionMatrix()}
      current.renderer.render(current.scene,current.camera);
      notify();
    }
    function enable(){if(destroyed)return;if(!base)capture();active=true;canvas.style.touchAction='none';notify()}
    function disable(){
      active=false;drag=null;
      if(base){current.camera.position.copy(base.position);current.camera.quaternion.copy(base.quaternion);if(current.camera.isOrthographicCamera){current.camera.zoom=base.zoom;current.camera.updateProjectionMatrix()}current.renderer.render(current.scene,current.camera)}
      base=null;yaw=0;pitch=0;zoom=1;notify();
    }
    function rotate(dx,dy){if(!active)return;yaw+=dx;pitch=Math.max(-1.2,Math.min(1.2,pitch+(dy||0)));apply()}
    function zoomBy(factor){if(!active)return;zoom=Math.max(.35,Math.min(3.5,zoom*factor));apply()}
    function reset(){if(!active)return;yaw=0;pitch=0;zoom=1;apply()}
    function point(e){var r=canvas.getBoundingClientRect();return{x:e.clientX-r.left,y:e.clientY-r.top}}
    listen(canvas,'pointerdown',function(e){if(!active)return;drag=point(e);canvas.setPointerCapture(e.pointerId);e.preventDefault()});
    listen(canvas,'pointermove',function(e){if(!active||!drag)return;var p=point(e),dx=p.x-drag.x,dy=p.y-drag.y;drag=p;rotate(dx*.008,dy*.006);e.preventDefault()});
    function release(){drag=null}
    listen(canvas,'pointerup',release);listen(canvas,'pointercancel',release);listen(canvas,'lostpointercapture',release);
    listen(canvas,'wheel',function(e){if(!active)return;zoomBy(e.deltaY>0?1.1:.9);e.preventDefault()},{passive:false});
    return{
      enable:enable,disable:disable,rotate:rotate,zoomBy:zoomBy,reset:reset,
      state:function(){return{enabled:active,yaw:yaw,pitch:pitch,zoom:zoom}},
      destroy:function(){disable();listeners.forEach(function(x){x[0].removeEventListener(x[1],x[2],x[3])});listeners=[];destroyed=true}
    };
  }
  w.CM3Inspect={create:create};
})(window);
