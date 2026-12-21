# 新账号注册、家庭管理与模型权限联调记录

本次执行的临时测试脚本如下。仅在 growdesk-server 根目录配合同级 Web 仓库重跑，使用独立临时目录，禁止指向已部署 Web。需要本机 Playwright 对应的浏览器，可替换下方 Chromium 可执行文件路径。本次使用已缓存的 1243 ARM64 版本。

```bash
set -eu
work=$(mktemp -d /tmp/gd-family-web-XXXXXXXX)
go build -o "$work/api" ./cmd/growdesk-api
(
  cd ../baby_panel_for_cecilia
  mkdir -p "$work/web"/{tests/api,scripts,data}
  cp -a app components generated lib stores types prisma next.config.ts next-env.d.ts package*.json postcss.config.mjs prisma.config.ts proxy.ts tsconfig.json "$work/web/"
  cp -a data/*.json "$work/web/data"
  cp scripts/{test-api.sh,test-server-common.sh,test-server-preflight.mjs,purge-test-data.ts} "$work/web/scripts"
  cp .env.test.example "$work/web/.env.test"
  cp -a --reflink=auto node_modules "$work/web/"
)
cat > "$work/web/runner.cjs" <<'EOF'
if(process.argv[1]?.endsWith('/next/dist/bin/next')) process.env.GROWDESK_ENABLED='1';
EOF
cat > "$work/web/tests/api/family-go.test.ts" <<'EOF'
import test from 'node:test';
import assert from 'node:assert/strict';
import {chromium} from 'playwright';
test('family management on isolated Go server',async t=>{
 const base='http://127.0.0.1:3089'
 assert.equal(process.env.TEST_BASE_URL,base)
 assert.equal((await (await fetch(base+'/api/app-config')).json()).chatImageLimit,1)
 const browser=await chromium.launch({headless:true,executablePath:'/home/ubuntu/.cache/ms-playwright/chromium_headless_shell-1243/chrome-headless-shell-linux-arm64/chrome-headless-shell'})
 t.after(async()=>{for(const context of browser.contexts())for(const page of context.pages()) console.log((await page.locator('body').innerText()).slice(0,430)); await browser.close()})
 async function register(label:string){
  const page=await browser.newPage({viewport:{width:375,height:812},serviceWorkers:'block'})
  page.on('dialog',d=>d.accept())
  page.on('pageerror',e=>console.error('browser error',e.message.slice(0,220)))
  page.on('response',r=>{if(r.status()>=400) console.log(r.status(),new URL(r.url()).pathname)})
  await page.route('**/*',r=>new URL(r.request().url()).origin===base?r.continue():r.abort())
  const username='test_'+label+Date.now()
  await page.goto(base+'/register')
  await page.locator('input[autocomplete=username]').fill(username)
  await page.locator('input[autocomplete=new-password]').fill('test_password_12345')
  await page.getByPlaceholder(/自定义称呼/).fill('test_'+label)
  const registered=page.waitForResponse(r=>r.url()===base+'/api/auth/register')
  await page.getByRole('button',{name:'创建账号与家庭空间'}).click()
  assert.equal((await registered).status(),201)
  await page.waitForURL(base+'/onboarding')
  await page.getByRole('button',{name:'家庭管理',exact:true}).click()
  await page.waitForURL(base+'/family')
  await page.getByRole('button',{name:'创建家庭',exact:true}).waitFor()
  await page.getByRole('button',{name:'生成邀请码',exact:true}).waitFor()
  console.log('PASS form registration',username,'onboarding > family management > create + invite')
  await page.getByText('test_'+label+'的家庭',{exact:true}).first().waitFor()
  for(const [path,method] of [['preferences','GET'],['preferences','PUT'],['chatgpt','GET'],['chatgpt','POST'],['backends','GET']]){
    const response=await page.request.fetch(base+'/api/ai/'+path,{method,headers:{origin:base},...(method==='GET'?{}:{data:{feature:'chat',modelId:'test_model',source:'api',profileId:'test_profile'}})})
    assert.equal(response.status(),path==='backends'?501:403,path+' '+method)
  }
  console.log('PASS settings API denial',username)
  return page
 }
 const a=await register('alice'),b=await register('bob')
 const click=(p:any,name:string)=>p.getByRole('button',{name,exact:true}).click({timeout:12000})
 const heading=(p:any,name:string)=>p.getByRole('heading',{name,exact:true}).waitFor({timeout:12000})
 await click(a,'退出家庭')
 await a.getByText(/家庭必须保留一位管理员/).waitFor({timeout:8000})
 await click(a,'生成邀请码')
 const code=await a.getByText(/^[0-9A-F]{12}$/).innerText({timeout:10000})
 await click(b,'加入家庭')
 await b.getByLabel('家庭邀请码',{exact:true}).fill(code)
 await click(b,'确认加入家庭')
 await heading(b,'test_alice的家庭')
 await a.reload()
 await click(a,'设为管理员')
 await a.getByRole('button',{name:'改为普通成员'}).waitFor()
 await click(a,'退出家庭')
 await a.getByText(/你还没有加入家庭/).waitFor()
 await a.goto(base+'/onboarding')
 await a.getByRole('button',{name:'加入家庭',exact:true}).waitFor({timeout:15000})
 await click(a,'创建家庭')
 await a.getByLabel('家庭名称').fill('test_created')
 await click(a,'确认创建家庭')
 await heading(a,'test_created')
 await click(a,'修改名称')
 await a.getByLabel('家庭名称').fill('test_renamed')
 await click(a,'确认修改名称')
 await heading(a,'test_renamed')
 await a.reload()
 await heading(a,'test_renamed')
 await click(b,'test_bob的家庭')
 await heading(b,'test_bob的家庭')
 await b.reload()
 await heading(b,'test_bob的家庭')
 await click(b,'test_alice的家庭')
 await heading(b,'test_alice的家庭')
 await click(b,'生成邀请码')
 const next=await b.getByText(/^[0-9A-F]{12}$/).innerText({timeout:10000})
 await click(a,'加入家庭')
 await a.getByLabel('家庭邀请码',{exact:true}).fill(next)
 await click(a,'确认加入家庭')
 await heading(a,'test_alice的家庭')
 await b.reload()
 await click(b,'设为管理员')
 await click(b,'改为普通成员')
 await b.getByRole('button',{name:'设为管理员'}).waitFor()
 await click(b,'移除')
 await b.getByRole('button',{name:'移除',exact:true}).waitFor({state:'detached'})
 await a.reload()
 await heading(a,'test_renamed')
 await click(a,'创建家庭')
 await a.getByLabel('家庭名称').fill('test_extra')
 await click(a,'确认创建家庭')
 await heading(a,'test_extra')
 await a.reload()
 await heading(a,'test_extra')
 assert.ok(await b.evaluate(()=>document.documentElement.scrollWidth<=innerWidth))
 await a.goto(base+'/settings#ai-models')
 await a.getByRole('navigation',{name:'主导航'}).waitFor()
 await a.getByRole('link',{name:/家庭管理/}).first().waitFor({state:'attached'})
 await a.getByText(/正在恢复登录状态/).waitFor({state:'detached'})
 assert.equal(await a.locator('a[href^="/settings"],#ai-models').count(),0)
 await a.screenshot({path:'../test-settings.png'})
 await a.setViewportSize({width:1440,height:960})
 assert.equal(await a.locator('a[href^="/settings"],#ai-models').count(),0)
 console.log('PASS no settings links and no model controls at 375px and 1440px')
 console.log('PASS UI registration, invite, join, promote, leave, empty, create, rename, switch, reload, remove and fallback')
})
EOF
cat > "$work/run.py" <<'EOF'
import runpy,subprocess,os,pathlib
tmp=pathlib.Path(__file__).parent
web=tmp/'web'
owned=runpy.run_path('scripts/go-family-management-integration.py')['FamilyEnvironment']()
try:
 owned.start()
 base=owned.serve(tmp/'api')
 assert base.startswith("http://127.0.0.1:")
 tools=runpy.run_path("scripts/go-family-management-integration.py")["tools"]
 data=tools.expect(base,'POST','/api/v1/auth/register',201,body={'username':'test_model_guard','password':'test_virtual_12345','displayName':'test_model_guard','deviceLabel':'test_device'})['data']
 token=data['accessToken']
 for effort in ['low','max']:
  res=tools.expect(base,'PUT','/api/v1/web/ai/preferences',403,body={'source':'api','feature':'chat','modelId':'test_model','profileId':'test_profile','reasoningEffort':effort},token=token)
  assert res['error']['code']=='FORBIDDEN'
 assert tools.expect(base,'GET','/api/v1/web/ai/preferences',200,token=token)['data']['preferences']==[]
 print('PASS unmodified Go access policy (403 and empty readback)',flush=True)
 subprocess.run(['npm','run','test:api:server','--','3089','tests/api/family-go.test.ts'],cwd=web,env=dict(PATH=os.environ['PATH'],HOME=str(tmp),PLAYWRIGHT_BROWSERS_PATH='/home/ubuntu/.cache/ms-playwright',GROWDESK_BACKEND='go',GROWDESK_WEB_ORIGIN='http://127.0.0.1:3089',GROWDESK_API_URL=base,NODE_OPTIONS='--require='+str(web/'runner.cjs'),NEXT_TELEMETRY_DISABLED='1',npm_config_offline='true'),check=True)
finally:
 owned.close()
 assert not owned.run(['docker','ps','-aq','--filter','label=growdesk.test.owner='+owned.owner])
EOF
python3 -B "$work/run.py"
```
