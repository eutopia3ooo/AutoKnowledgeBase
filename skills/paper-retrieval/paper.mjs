/** Direct portable entry to the owner's paper_read workflow. No registry or user profile needed. */
import {readFileSync,statSync} from 'node:fs';
import {runPaperRead} from './engine/paper/reader.mjs';
const flags=process.argv.slice(2);
try {
  if(flags[0]==='--help'||!flags.length) {
    console.log('node skills/paper-retrieval/paper.mjs --file request.json | --json JSON\nsearch info versions sections read figures references download');
  } else {
    if(flags.length!==2||!['--file','--json'].includes(flags[0])) throw Error('使用 --file request.json 或 --json JSON。');
    if(flags[0]==='--file'&&statSync(flags[1]).size>524288) throw Error('参数文件过大。');
    const args=JSON.parse((flags[0]==='--file'?readFileSync(flags[1],'utf8'):flags[1]).replace(/^\uFEFF/,''));
    if(!args||Array.isArray(args)||!['search','info','versions','sections','read','figures','references','download'].includes(args.action))
      throw Error('请检查论文工具动作。');
    for(const name of ['id','url','doi','arxivId','filePath','outDir','filename','query'])
      if(args[name]!==undefined&&(typeof args[name]!=='string'||args[name].length>4096||args[name].includes('\0')))throw Error('无效字段 '+name);
    if(args.filename && (/[\\/:]/.test(args.filename)||/^(?:CON|PRN|AUX|NUL|COM\d|LPT\d)(?:\.|$)/i.test(args.filename)))throw Error('文件名不能是路径或设备名。');
    if(args.filePath && !/\.pdf$/i.test(args.filePath))throw Error('本地输入仅接受 PDF。');
    const answer=await runPaperRead(args);
    if(answer.action==='download'&&answer.ok)answer.verification='candidate_only';
    console.log(JSON.stringify(answer));
    if(answer.ok===false)process.exitCode=2;
  }
} catch(e) {
  console.log(JSON.stringify({ok:false,error:String(e.message).slice(0,640)}));
  process.exitCode=2;
}
