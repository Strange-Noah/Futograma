// Offline CLI. JSON is sent to stdout only. Source directories are never modified.
import {parseArgs} from 'node:util';
import {timeline} from '../web/rotation.mjs';
import {report} from '../web/rotation-report.mjs';
import {browserDirectory, historyFile} from './inputs.mjs';

const {values} = parseArgs({options:{
  data:{type:'string', multiple:true}, history:{type:'string'},
  from:{type:'string'}, through:{type:'string'}, club:{type:'string'},
  details:{type:'boolean'}, help:{type:'boolean'}
}});
if (values.help || (!values.data && !values.history)) {
  console.error('node analysis/run.mjs [--data DIR] [--history FILE] [--from YYYY-MM-DD] ' +
    '[--through YYYY-MM-DD] [--club ID] [--details]');
  if (!values.help) process.exitCode = 2;
} else {
  const {data=[], history, ...filters} = values;
  const sources = history ? [await historyFile(history)] : [];
  sources.push(...data.map(browserDirectory));
  const result = report(timeline(sources), filters);
  if (!result.clubs.length) throw Error('No matching club fixtures');
  console.log(JSON.stringify({schema:1, sources:sources.map(s => s.version), ...result}));
}
