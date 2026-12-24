import {spawnSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
const bridge=fileURLToPath(new URL('./pdf_bridge.py',import.meta.url));
function operate(action,buffer,options={}) {
  const child=spawnSync(process.env.AKB_PYTHON||'python',['-B','-X','utf8',bridge,action,JSON.stringify(options)],{
    input:buffer,maxBuffer:6*1024*1024,windowsHide:true,timeout:80000
  });
  if(child.error||child.status!==0)throw new Error(child.error?.message||child.stderr.toString('utf8').trim().slice(-360));
  return JSON.parse(child.stdout.toString('utf8'));
}
export const pdfInfo=b=>operate('info',b);
export const pdfExtract=(b,opt)=>operate('read',b,opt);
export const pdfRenderPages=(b,opt)=>operate('figures',b,opt);
