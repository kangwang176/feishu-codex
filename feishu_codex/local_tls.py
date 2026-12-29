"""Per-user loopback TLS. Only an explicit setup command may add trust."""
import datetime
import ipaddress
import os
import secrets
import ssl
import subprocess
import tempfile
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from feishu_codex.vault import transform

IP="127.0.0.1"
PROFILE="loopback-tls.dpapi"
PUBLIC="loopback-server.cer"


def issue():
    now=datetime.datetime.now(datetime.timezone.utc)
    key=ec.generate_private_key(ec.SECP256R1())
    subject=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,"Feishu Codex local 127.0.0.1")])
    certificate=(x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now-datetime.timedelta(minutes=5)).not_valid_after(now+datetime.timedelta(days=365))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(IP))]),False)
        .add_extension(x509.BasicConstraints(ca=False,path_length=None),True)
        .add_extension(x509.KeyUsage(True,False,False,False,False,False,False,False,False),True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),False)
        .sign(key,hashes.SHA256()))
    return certificate,key


def write_profile(path,cert,key):
    private=key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption())
    protected=transform(cert.public_bytes(serialization.Encoding.PEM)+private)
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        tmp=Path(f.name)
    try:
        tmp.write_bytes(protected)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def read_profile(path):
    data=transform(path.read_bytes(),decrypt=True)
    cert=x509.load_pem_x509_certificate(data)
    key=serialization.load_pem_private_key(data[data.index(b"-----BEGIN PRIVATE KEY-----"):],None)
    if (cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
        or cert.extensions.get_extension_for_class(x509.KeyUsage).value.key_cert_sign
        or list(cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value)!=[ExtendedKeyUsageOID.SERVER_AUTH]
        or list(cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value)!=[x509.IPAddress(ipaddress.ip_address(IP))]
        or key.public_key()!=cert.public_key()):
        raise ValueError("Invalid loopback identity")
    cert.verify_directly_issued_by(cert)
    return cert,key


def context(root):
    path=root/PROFILE
    if not path.exists():
        return None
    cert,key=read_profile(path)
    if cert.not_valid_after_utc<=datetime.datetime.now(datetime.timezone.utc):
        raise ValueError("Expired HTTPS certificate")
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version=ssl.TLSVersion.TLSv1_2
    password=secrets.token_bytes(32).hex().encode()
    with tempfile.TemporaryDirectory(dir=root) as d:
        chain=Path(d)/"endpoint.pem"
        chain.write_bytes(cert.public_bytes(serialization.Encoding.PEM)+
                          key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,
                          serialization.BestAvailableEncryption(password)))
        ctx.load_cert_chain(str(chain),password=password)
    return ctx


def enable(root):
    """Invoked explicitly by the Windows user. Never install a signing CA."""
    root.mkdir(parents=True,exist_ok=True)
    path=root/PROFILE
    candidate=root/"loopback-pending.dpapi"
    if path.exists():
        cert,key=read_profile(path)
        if cert.not_valid_after_utc>datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(days=14):
            write_profile(candidate,cert,key)
        else:
            write_profile(candidate,*issue())
    elif not candidate.exists():
        write_profile(candidate,*issue())
    cert,key=read_profile(candidate)
    public=cert.public_bytes(serialization.Encoding.DER)
    exe=Path(os.environ["SystemRoot"])/"System32"/"certutil.exe"
    # Hand only the public certificate to certutil, never a key or browser token.
    with tempfile.TemporaryDirectory(dir=root) as d:
        source=Path(d)/PUBLIC
        source.write_bytes(public)
        subprocess.run([str(exe),"-user","-addstore","Root",str(source)],check=True,
                       creationflags=subprocess.CREATE_NO_WINDOW,timeout=180)
    if not any(blob==public for blob,encoding,_ in ssl.enum_certificates("ROOT") if encoding=="x509_asn"):
        raise OSError("Local certificate trust not confirmed")
    (root/PUBLIC).write_bytes(public)
    candidate.replace(path)
    return cert.fingerprint(hashes.SHA256()).hex()
