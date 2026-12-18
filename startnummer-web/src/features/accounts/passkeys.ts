// Passkey ceremonies with the browser's WebAuthn JSON helpers.

type Options = Record<string, unknown>;
type JsonCredential = Record<string, unknown>;
type JsonCapable = PublicKeyCredential & { toJSON(): JsonCredential };
type Parsers = {
  parseCreationOptionsFromJSON(options: Options): PublicKeyCredentialCreationOptions;
  parseRequestOptionsFromJSON(options: Options): PublicKeyCredentialRequestOptions;
};

function parsers(): Parsers | null {
  const constructor = window.PublicKeyCredential as unknown as Partial<Parsers> | undefined;
  return constructor?.parseCreationOptionsFromJSON && constructor.parseRequestOptionsFromJSON
    ? (constructor as Parsers)
    : null;
}

export function passkeysSupported() {
  return window.isSecureContext && parsers() !== null;
}

function cancelled(error: unknown) {
  if (error instanceof DOMException && ['NotAllowedError', 'AbortError'].includes(error.name))
    return new Error('The passkey prompt was closed. Try again when you are ready.');
  if (error instanceof DOMException && error.name === 'InvalidStateError')
    return new Error('This passkey is already registered for your account.');
  return error instanceof Error ? error : new Error('The passkey could not be used.');
}

export async function createPasskey(options: Options) {
  const parse = parsers();
  if (!parse) throw new Error('This browser does not support passkeys.');
  try {
    const credential = (await navigator.credentials.create({
      publicKey: parse.parseCreationOptionsFromJSON(options),
    })) as JsonCapable | null;
    if (!credential) throw new Error('No passkey was created.');
    return credential.toJSON();
  } catch (error) {
    throw cancelled(error);
  }
}

export async function getPasskey(options: Options) {
  const parse = parsers();
  if (!parse) throw new Error('This browser does not support passkeys.');
  try {
    const credential = (await navigator.credentials.get({
      publicKey: parse.parseRequestOptionsFromJSON(options),
    })) as JsonCapable | null;
    if (!credential) throw new Error('No passkey was selected.');
    return credential.toJSON();
  } catch (error) {
    throw cancelled(error);
  }
}
