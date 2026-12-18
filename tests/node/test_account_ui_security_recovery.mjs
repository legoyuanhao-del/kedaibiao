import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { useTheme } from '../../web/src/composables/useTheme.js'
import { accountActionError, pendingPasswordNotice } from '../../web/src/auth/securityOperation.js'
const known={op_id:'synthetic-op',password_changed:true,cleanup_pending:true,code:'PASSWORD_CHANGED_CLEANUP_PENDING',message:'密码已改，会话处理未完成。'}
const unknown={...known,password_changed:null,code:'PASSWORD_UPDATE_UNKNOWN'}
const notChanged={...known,password_changed:false,code:'PASSWORD_NOT_CHANGED_STATE_PENDING'}
assert.match(pendingPasswordNotice(notChanged),/密码未修改，安全状态尚需处理/)
assert.doesNotMatch(pendingPasswordNotice(notChanged),/结果未知|修改成功/)
assert.equal(pendingPasswordNotice({...notChanged,cleanup_pending:false}),'密码未修改，请检查提示后重试。')
assert.match(pendingPasswordNotice(known),/密码已修改成功/)
assert.match(pendingPasswordNotice(unknown),/结果未知/)
assert.doesNotMatch(pendingPasswordNotice(unknown),/已修改成功/)
const err=accountActionError({detail:known},503)
assert.equal(err.details,known);assert.equal(err.status,503)
const ref=value=>({value}),computed=fn=>({get value(){return fn()}})
let mode='partial',calls=[],logoutOK=true
const auth={user:{id:29,email_verified:true},finishSecurityChange:async()=>logoutOK,restore:async()=>true}
const context=vm.createContext({ref,computed,useTheme,watch:()=>{},onMounted:()=>{},onUnmounted:()=>{},useRoute:()=>({query:{}}),useRouter:()=>({}),useCoverPreference:()=>({}),useAuthStore:()=>auth,account:async()=>({pending_security_operation:known}),pendingPasswordNotice,usernameError:()=>undefined,accountDestination:()=>'/me',ledgerEntryText:()=>'',Date,clearInterval,setInterval,
 accountAction:async(path,body)=>{calls.push({path,body});if(mode==='partial')throw accountActionError({detail:known},503);if(mode==='false-pending')throw accountActionError({detail:notChanged},503);if(mode==='false-clean')throw accountActionError({detail:{...notChanged,cleanup_pending:false,op_id:undefined}},503);if(mode==='unknown')throw accountActionError({detail:unknown},503);return {status:'OK',password_changed:mode==='recover-unknown'?null:mode==='recover-false'?false:true,cleanup_pending:false,reauthenticate:true}}})
const script=fs.readFileSync('web/src/views/AccountView.vue','utf8').split('<script setup>')[1].split('</script>')[0].replace(/^import .*\n/gm,'')
vm.runInContext(script+'\nglobalThis.test={securityAction,recoverPassword,closeOldSession,load,pendingSecurity,currentPassword,newPassword,recoveryPassword,message,error,sessionClosed};',context)
const t=context.test
t.currentPassword.value='synthetic-old';t.newPassword.value='synthetic-new'
await t.securityAction('password')
assert.equal(calls.length,1);assert.equal(t.pendingSecurity.value.password_changed,true)
assert.equal(t.currentPassword.value,'');assert.equal(t.newPassword.value,'')
assert.match(t.message.value,/密码已修改成功/)
mode='recover-unknown';t.recoveryPassword.value='synthetic-current';logoutOK=false
await t.recoverPassword()
assert.equal(calls.at(-1).path,'security/password/recover')
assert.equal(calls.at(-1).body.op_id,'synthetic-op')
assert.equal(t.recoveryPassword.value,'');assert.equal(t.sessionClosed.value,false)
assert.match(t.message.value,/退出结果尚未确认/)
logoutOK=true;await t.closeOldSession()
assert.match(t.message.value,/上次改密结果仍未知/)
assert.equal(calls.filter(c=>c.path==='security/password').length,1,'恢复绝不再次改密')
mode='unknown';await t.securityAction('password')
assert.equal(t.pendingSecurity.value.password_changed,null)
assert.match(t.message.value,/结果未知/)
await t.load();assert.equal(t.pendingSecurity.value.op_id,'synthetic-op','刷新从服务器恢复待处理操作')
mode='false-pending';await t.securityAction('password');assert.equal(t.pendingSecurity.value.password_changed,false);assert.match(t.message.value,/密码未修改，安全状态尚需处理/)
mode='recover-false';t.recoveryPassword.value='synthetic-current';await t.recoverPassword();assert.match(t.message.value,/密码未修改，安全状态处理已完成/);assert.doesNotMatch(t.message.value,/结果仍未知|密码已修改/)
mode='false-clean';await t.securityAction('password');assert.equal(t.pendingSecurity.value,null);assert.equal(t.message.value,'密码未修改，请检查提示后重试。')
console.log(JSON.stringify({partialSuccessPreserved:true,unknownNotCalledSuccess:true,recoveryOnlyRevokes:true,logoutFailurePreserved:true,pendingReloaded:true}))
