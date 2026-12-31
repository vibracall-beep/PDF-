"""PAdES signing with a selected macOS identity. Never export a private key."""
from __future__ import annotations
import hashlib
import re
import sys

from asn1crypto import x509
from cryptography import x509 as crypto_x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from pyhanko.sign.signers import Signer


class LocalIdentitySigner(Signer):
    def __init__(self, der, fingerprint, callback):
        if hashlib.sha256(der).hexdigest()!=fingerprint:
            raise ValueError('A identidade selecionada mudou. Escolha novamente.')
        self.public=crypto_x509.load_der_x509_certificate(der).public_key()
        if isinstance(self.public,rsa.RSAPublicKey) and self.public.key_size>=2048:
            self.kind='rsa'
        elif isinstance(self.public,ec.EllipticCurvePublicKey) and self.public.key_size>=256:
            self.kind='ec'
        else:
            raise ValueError('Escolha um certificado RSA de pelo menos 2048 bits ou EC de pelo menos 256 bits.')
        cert=x509.Certificate.load(der)
        if cert.key_usage_value is not None and not {'digital_signature','non_repudiation'}.intersection(cert.key_usage_value.native):
            raise ValueError('O uso deste certificado não inclui assinatura de documentos.')
        if cert.ca:
            raise ValueError('Escolha uma identidade pessoal, não o certificado de uma autoridade.')
        self.callback=callback
        super().__init__(signing_cert=cert)

    async def async_sign_raw(self,data,digest_algorithm,dry_run=False):
        if digest_algorithm.lower()!='sha256':
            raise ValueError('A assinatura pelo Chaves aceita SHA-256.')
        size=(self.public.key_size+7)//8
        if dry_run:
            # Sizing must never ask the Keychain to sign a dummy message.
            return bytes(size if self.kind=='rsa' else 2*size+12)
        signature=self.callback(self.kind,data)
        try:
            if self.kind=='rsa': self.public.verify(signature,data,padding.PKCS1v15(),hashes.SHA256())
            else: self.public.verify(signature,data,ec.ECDSA(hashes.SHA256()))
        except Exception:
            raise ValueError('O certificado selecionado não corresponde à assinatura recebida.') from None
        return signature


def make_identity_signer(security,identity,der,fingerprint):
    def sign(kind,data):
        status,key=security.SecIdentityCopyPrivateKey(identity,None)
        if status!=0 or key is None:
            raise ValueError('O macOS não autorizou o uso da identidade selecionada.')
        algorithm=(security.kSecKeyAlgorithmRSASignatureMessagePKCS1v15SHA256 if kind=='rsa'
                   else security.kSecKeyAlgorithmECDSASignatureMessageX962SHA256)
        if not security.SecKeyIsAlgorithmSupported(key,security.kSecKeyOperationTypeSign,algorithm):
            raise ValueError('Esta identidade não oferece assinatura com SHA-256 no macOS.')
        from Foundation import NSData
        message=NSData.dataWithBytes_length_(data,len(data))
        signature,error=security.SecKeyCreateSignature(key,algorithm,message,None)
        if error is not None or not signature:
            raise ValueError('Assinatura cancelada ou recusada pelo macOS.')
        return bytes(signature)
    return LocalIdentitySigner(der,fingerprint,sign)


def select_identity(security,identities,fingerprint):
    for identity in identities:
        status,certificate=security.SecIdentityCopyCertificate(identity,None)
        if status or certificate is None: continue
        der=bytes(security.SecCertificateCopyData(certificate))
        if hashlib.sha256(der).hexdigest()==fingerprint:
            return make_identity_signer(security,identity,der,fingerprint)
    raise ValueError('A identidade não está disponível. Confira o certificado no Acesso às Chaves.')


def selected_signer(options):
    fingerprint=options.get('identity_sha256')
    if not isinstance(fingerprint,str) or not re.fullmatch('[0-9a-f]{64}',fingerprint):
        raise ValueError('Selecione uma identidade do macOS.')
    if options.get('certificate') or options.get('certificate_password'):
        raise ValueError('Escolha uma única origem de certificado.')
    if sys.platform!='darwin':
        raise ValueError('A assinatura pelo Acesso às Chaves exige macOS.')
    import Security as sec
    status,identities=sec.SecItemCopyMatching({sec.kSecClass:sec.kSecClassIdentity,
        sec.kSecReturnRef:True,sec.kSecMatchLimit:sec.kSecMatchLimitAll},None)
    if status or not identities:
        raise ValueError('Nenhuma identidade de assinatura está acessível no macOS.')
    return select_identity(sec,identities,fingerprint)
