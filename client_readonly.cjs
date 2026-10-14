'use strict';
// Independent read-only SQLCipher bridge. Never load the client's main module.
const fs = require('fs'), path = require('path'), crypto = require('crypto');
const MAX_OUTPUT = 64 * 1024 * 1024;
const md5 = value => crypto.createHash('md5').update(value).digest('hex');
const fail = message => { throw new Error(message); };
function safeError(error) {
  return /file is encrypted|not a database|SQLITE_NOTADB/i.test(error.message || '')
    ? '无法读取客户端资料库：账号不匹配、密钥或数据库格式不兼容。'
    : (error.publicMessage || '读取客户端资料库失败；未修改客户端数据。');
}
function publicFail(message) { const e = new Error(message); e.publicMessage = message; throw e; }
async function run(request) {
  if (!['list_books', 'read_book'].includes(request.action)) publicFail('不支持的只读操作。');
  if (typeof request.user_id !== 'string' || !request.user_id) publicFail('缺少客户端账号编号。');
  const file = path.resolve(request.db_path || '');
  if (!/^\d+$/.test(request.user_id) || path.basename(path.dirname(file)) !== md5(request.user_id) || path.basename(file).toLowerCase() !== 'chapter.db') publicFail('资料库目录与账号编号不匹配。');
  if (!fs.statSync(file).isFile()) publicFail('客户端资料库不存在。');
  let binding;
  try { binding = require(request.driver_path); } catch (_) { publicFail('SQLCipher 只读驱动不可用，请检查客户端版本及本机运行环境。'); }
  for (const proto of [binding.Database.prototype, binding.Statement.prototype]) {
    for (const key in require('events').EventEmitter.prototype) proto[key] = require('events').EventEmitter.prototype[key];
  }
  const db = await new Promise((resolve, reject) => { const value = new binding.Database(file, binding.OPEN_READONLY, err => err ? reject(err) : resolve(value)); });
  const exec = sql => new Promise((resolve, reject) => db.exec(sql, err => err ? reject(err) : resolve()));
  const all = (sql, values = []) => new Promise((resolve, reject) => {
    const statement = new binding.Statement(db, sql, err => {
      if (err) return reject(err);
      statement.all(values, (error, rows) => statement.finalize(() => error ? reject(error) : resolve(rows)));
    });
  });
  let transaction = false;
  try {
    // Derived key is hex only; user input is never interpolated into SQL.
    await exec(`PRAGMA key='${md5(request.user_id + 'yuewen')}'; PRAGMA query_only=ON; BEGIN`);
    transaction = true;
    const required = {
      BookModels: ['CBID','title','isDelete','personalNovel','localCBID'],
      VolumeModels: ['CVID','CBID','localCVID','volumesort','volumename','showtitle','createtime','isDelete'],
      chapterModels: ['CCID','CBID','CVID','chaptertitle','content','actualwords','chaptersort','volInnerSort','sortUuid','status','createtime','isDelete','hasImg','multimodal'],
      DbVersionModels: ['version','dbVersion']
    };
    for (const [table, columns] of Object.entries(required)) {
      const rows = await all(`PRAGMA table_info("${table}")`);
      const names = new Set(rows.map(row => row.name));
      if (columns.some(column => !names.has(column))) publicFail('客户端资料库结构不受支持，请先核对版本。');
    }
    const versions = await all('SELECT version,dbVersion FROM DbVersionModels LIMIT 2');
    if (versions.length !== 1 || versions[0].version !== '5.24.0' || Number(versions[0].dbVersion) !== 12) publicFail('当前仅支持作家助手 5.24.0 / 数据结构 12。');
    const books = await all('SELECT CBID AS id,title,personalNovel,localCBID FROM BookModels WHERE isDelete=0 AND CBID IS NOT NULL ORDER BY rowid LIMIT 1001');
    if (books.length > 1000) publicFail('作品数量超过读取上限。');
    if (request.action === 'list_books') return books;
    const book = books.find(row => row.id === request.book_id);
    if (!book) publicFail('作品不存在或已删除，请重新选择作品。');
    const ids = [book.id];
    if (book.personalNovel && book.localCBID && book.localCBID !== book.id) ids.push(book.localCBID);
    const placeholders = ids.map(() => '?').join(',');
    const volumes = await all(`SELECT CVID,CBID,localCVID,volumesort,volumename,showtitle FROM VolumeModels WHERE CBID IN (${placeholders}) AND isDelete=0 ORDER BY CAST(volumesort AS INTEGER),createtime LIMIT 10001`, ids);
    const chapters = await all(`SELECT CCID,CBID,CVID,chaptertitle,content,actualwords,chaptersort,volInnerSort,sortUuid,status,hasImg,multimodal FROM chapterModels WHERE CBID IN (${placeholders}) AND isDelete=0 AND COALESCE(status,'')<>'7' ORDER BY CASE WHEN status IN ('2','3','4') THEN 0 ELSE 1 END,CAST(chaptersort AS INTEGER),CASE WHEN volInnerSort=0 THEN 1 ELSE 0 END,volInnerSort,createtime,CAST(sortUuid AS INTEGER) LIMIT 10001`, ids);
    if (volumes.length > 10000 || chapters.length > 10000) publicFail('分卷或章节数量超过读取上限。');
    const ordered = [], used = new Set();
    for (const volume of volumes) {
      // Client's -10 volume is excluded from normal saved-manuscript ingestion.
      if (String(volume.volumesort) === '-10') continue;
      for (const chapter of chapters) if (chapter.CVID === volume.CVID || (volume.localCVID && chapter.CVID === volume.localCVID)) {
        if (used.has(chapter.CCID)) publicFail('章节关联多个分卷，无法可靠读取。');
        used.add(chapter.CCID);
        ordered.push({...chapter, part: volume.showtitle || volume.volumename || '未命名分卷'});
      }
    }
    const excluded = new Set(volumes.filter(v => String(v.volumesort) === '-10').flatMap(v => [v.CVID,v.localCVID]).filter(Boolean));
    if (chapters.some(c => !used.has(c.CCID) && !excluded.has(c.CVID))) publicFail('有章节未关联到有效分卷，已停止读取以避免漏章。');
    return {id:book.id,title:book.title,chapters:ordered,missing:ordered.filter(c => c.content === null || (c.content === '' && Number(c.actualwords)>0)).map(c => ({id:c.CCID,title:c.chaptertitle}))};
  } finally {
    try { if (transaction) await exec('ROLLBACK'); }
    finally { await new Promise((resolve, reject) => db.close(err => err ? reject(err) : resolve())); }
  }
}
let input = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', chunk => { input += chunk; if (Buffer.byteLength(input) > 65536) { process.stderr.write('Request too large'); process.exit(2); } });
process.stdin.on('end', async () => {
  try {
    const result = await run(JSON.parse(input));
    const output = JSON.stringify({ok:true,result});
    if (Buffer.byteLength(output) > MAX_OUTPUT) publicFail('读取结果超过 64 MiB 上限，请减少单作品本地内容。');
    process.stdout.write(output);
  } catch (error) {
    process.stdout.write(JSON.stringify({ok:false,error:safeError(error)}));
    process.exitCode = 1;
  }
});
