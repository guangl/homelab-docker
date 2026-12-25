import {createServer} from 'node:http';
import {readFileSync} from 'node:fs';
import {BlockList, isIPv4} from 'node:net';
import {Provider} from 'oidc-provider';

const identity = JSON.parse(readFileSync('/run/secrets/identity.json', 'utf8'));
const prefix = '/home-login';
const origin = 'https://photo.guangluo.top';
const clientId = 'immich-home';
const lan = new BlockList();
lan.addSubnet('192.168.10.0', 24, 'ipv4');

const provider = new Provider(origin + prefix, {
  clients: [{
    client_id: clientId,
    client_secret: identity.secret,
    redirect_uris: [origin + '/auth/login', origin + '/user-settings'],
    response_types: ['code'],
    grant_types: ['authorization_code'],
    token_endpoint_auth_method: 'client_secret_post',
  }],
  jwks: {keys: [identity.key]},
  cookies: {keys: [identity.cookie], names: {
    session: 'home_session', interaction: 'home_interaction', resume: 'home_resume',
  }},
  responseTypes: ['code'],
  pkce: {required: () => true},
  features: {
    devInteractions: {enabled: false},
    rpInitiatedLogout: {enabled: false},
    pushedAuthorizationRequests: {enabled: false},
  },
  claims: {openid: ['sub'], email: ['email', 'email_verified']},
  async findAccount(ctx, sub) {
    if (sub !== identity.subject) return undefined;
    return {accountId: sub, claims: async () => ({sub, email: identity.email, email_verified: true})};
  },
  interactions: {url: (ctx, interaction) => prefix + '/continue/' + interaction.uid},
});
provider.proxy = true;
const handle = provider.callback();

async function authorize(req, res, uid) {
  const {params, prompt, session, grantId, uid: expected} = await provider.interactionDetails(req, res);
  if (uid !== expected || params.client_id !== clientId) return res.writeHead(403).end();
  if (prompt.name === 'login') {
    return provider.interactionFinished(req, res, {login: {accountId: identity.subject, remember: false}},
      {mergeWithLastSubmission: false});
  }
  if (prompt.name !== 'consent' || session.accountId !== identity.subject) return res.writeHead(403).end();
  const grant = grantId ? await provider.Grant.find(grantId)
    : new provider.Grant({clientId, accountId: identity.subject});
  grant.addOIDCScope('openid email');
  return provider.interactionFinished(req, res, {consent: {grantId: await grant.save()}},
    {mergeWithLastSubmission: true});
}

// Only the back-channel endpoints are needed by the Immich container outside the LAN.
const backChannel = new Set(['/.well-known/openid-configuration', '/jwks', '/token', '/me']);
createServer(async (req, res) => {
  if (!req.url.startsWith(prefix + '/')) return res.writeHead(404).end();
  req.originalUrl = req.url;
  req.url = req.url.slice(prefix.length);
  const path = req.url.split('?')[0];
  const ip = req.headers['x-real-ip'];
  if (!backChannel.has(path) && (!isIPv4(ip) || !lan.check(ip, 'ipv4'))) {
    return res.writeHead(403).end();
  }
  try {
    if (path.startsWith('/continue/')) {
      await authorize(req, res, path.slice('/continue/'.length));
    } else {
      await handle(req, res);
    }
  } catch (error) {
    console.error('Interaction failed', error.name);
    if (!res.headersSent) res.writeHead(400);
    res.end();
  }
}).listen(3010, '127.0.0.1');
