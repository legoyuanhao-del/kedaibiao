/* 本地 GLB 2.0 最小读取器：支持本批 Tripo 分割模型所需 POSITION/NORMAL/UV、索引与节点 TRS。
 * 不访问外部资源；只加载调用方指定的同源本地 GLB。 */
(function(w){
  function typedArray(type){
    if(type===5120)return Int8Array;if(type===5121)return Uint8Array;
    if(type===5122)return Int16Array;if(type===5123)return Uint16Array;
    if(type===5125)return Uint32Array;if(type===5126)return Float32Array;
    throw new Error('不支持的 GLB componentType '+type);
  }
  function parse(buffer,T){
    var dv=new DataView(buffer);if(dv.getUint32(0,true)!==0x46546C67)throw new Error('GLB magic 错误');
    if(dv.getUint32(4,true)!==2)throw new Error('仅支持 GLB 2.0');
    var off=12,doc=null,bin=null;
    while(off<dv.byteLength){var len=dv.getUint32(off,true),type=dv.getUint32(off+4,true);off+=8;
      if(type===0x4E4F534A)doc=JSON.parse(new TextDecoder().decode(new Uint8Array(buffer,off,len)));
      else if(type===0x004E4942)bin=buffer.slice(off,off+len);off+=len}
    if(!doc||!bin)throw new Error('GLB 缺 JSON/BIN 块');
    function accessor(i){var a=doc.accessors[i],bv=doc.bufferViews[a.bufferView],C=typedArray(a.componentType),n={SCALAR:1,VEC2:2,VEC3:3,VEC4:4,MAT4:16}[a.type];
      var byteOff=(bv.byteOffset||0)+(a.byteOffset||0),count=a.count*n;
      if(!bv.byteStride||bv.byteStride===n*C.BYTES_PER_ELEMENT)return new C(bin,byteOff,count);
      var out=new C(count),stride=bv.byteStride/C.BYTES_PER_ELEMENT;
      for(var k=0;k<a.count;k++)for(var j=0;j<n;j++)out[k*n+j]=C[(byteOff/C.BYTES_PER_ELEMENT)+k*stride+j];
      return out}
    function geometry(mi,pi){var prim=doc.meshes[mi].primitives[pi],g=new T.BufferGeometry(),attrs=prim.attributes;
      ['POSITION','NORMAL','TEXCOORD_0'].forEach(function(name){if(attrs[name]!=null){var ai=attrs[name],a=doc.accessors[ai];g.setAttribute(name==='TEXCOORD_0'?'uv':name.toLowerCase(),new T.BufferAttribute(accessor(ai),a.type==='VEC2'?2:3))}});
      if(prim.indices!=null)g.setIndex(new T.BufferAttribute(accessor(prim.indices),1));return g}
    var root=new T.Group();root.name='tripo-segmented-trex-skeleton';
    (doc.nodes||[]).forEach(function(n,ni){if(n.mesh==null)return;
      var meshDef=doc.meshes[n.mesh];(meshDef.primitives||[]).forEach(function(_,pi){
        var mat=new T.MeshStandardMaterial({color:0xE8DDC8,roughness:.66,metalness:.08,transparent:true,opacity:1,depthWrite:false});
        var m=new T.Mesh(geometry(n.mesh,pi),mat);m.name=n.name||('part_'+ni);m.userData.partIndex=ni;
        if(n.matrix){m.matrixAutoUpdate=false;m.matrix.fromArray(n.matrix)}else{
          if(n.translation)m.position.fromArray(n.translation);if(n.rotation)m.quaternion.fromArray(n.rotation);if(n.scale)m.scale.fromArray(n.scale)}
        root.add(m)})});
    return root;
  }
  w.MiniGLB={load:function(url,T){return new Promise(function(resolve,reject){var x=new XMLHttpRequest();x.open('GET',url,true);x.responseType='arraybuffer';
      x.onload=function(){if(x.status>=200&&x.status<300){try{resolve(parse(x.response,T))}catch(e){reject(e)}}else reject(new Error('GLB HTTP '+x.status))};
      x.onerror=function(){reject(new Error('本地 GLB 读取失败'))};x.send(null)})},parse:parse};
})(window);
