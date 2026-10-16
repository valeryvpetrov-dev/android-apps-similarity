"""Certificates are signer identities, not APK signature containers."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from script import signing_certificate_evidence as certificates
from script import packaging_evidence
from script.signing_view import extract_apk_signature_hash


class CertificateEvidenceTests(unittest.TestCase):
    def run_verifier(self, output: str, returncode: int = 0):
        with tempfile.NamedTemporaryFile(suffix=".apk") as apk:
            with mock.patch.object(certificates, "resolve_apksigner", return_value=Path("/sdk/apksigner")), mock.patch.object(
                certificates.subprocess, "run", return_value=subprocess.CompletedProcess([], returncode, output, "")
            ) as run:
                result = certificates.extract_signing_certificates(apk.name)
                self.assertIn("--min-sdk-version", run.call_args.args[0])
                self.assertIn("--max-sdk-version", run.call_args.args[0])
                self.assertEqual(run.call_args.kwargs["timeout"], 20)
                return result

    def test_verified_signer_digest_ignores_public_key_source_stamp_and_chain(self):
        result = self.run_verifier("\n".join([
            "Number of signers: 1", "Signer #1 certificate SHA-256 digest: " + "A" * 64,
            "Signer #1 public key SHA-256 digest: " + "b" * 64,
            "Source Stamp Signer certificate SHA-256 digest: " + "c" * 64,
            "Signer #1 certificate #2 SHA-256 digest: " + "d" * 64,
        ]))
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["sha256s"], ["a" * 64])
        self.assertEqual(result["verification_api_level"], 36)

    def test_all_signers_are_returned_order_independently(self):
        result = self.run_verifier("Number of signers: 2\nSigner #2 certificate SHA-256 digest: " + "b" * 64 + "\nSigner #1 certificate SHA-256 digest: " + "a" * 64)
        self.assertEqual(result["sha256s"], ["a" * 64, "b" * 64])

    def test_failed_verification_does_not_trust_printed_certificate(self):
        result = self.run_verifier("Number of signers: 1\nSigner #1 certificate SHA-256 digest: " + "a" * 64, 1)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["sha256s"], [])

    def test_incomplete_or_ambiguous_output_is_unknown(self):
        outputs = ["", "Number of signers: 0", "Number of signers: 2\nSigner #1 certificate SHA-256 digest: " + "a" * 64,
                   "Number of signers: 1\nSigner #2 certificate SHA-256 digest: " + "a" * 64,
                   "Number of signers: 1\nSigner #1 certificate SHA-256 digest: invalid",
                   "Number of signers: 1\nSigner #1 certificate SHA-256 digest: " + "a" * 64 + "\nSigner #1 certificate SHA-256 digest: " + "b" * 64]
        for output in outputs:
            with self.subTest(output=output):
                self.assertEqual(self.run_verifier(output)["status"], "unknown")

    def test_missing_input_and_unavailable_tool_are_unknown(self):
        self.assertEqual(certificates.extract_signing_certificates(None)["status"], "unknown")
        with tempfile.NamedTemporaryFile() as apk, mock.patch.object(certificates, "resolve_apksigner", return_value=None):
            self.assertEqual(certificates.extract_signing_certificates(apk.name)["reason"], "verifier_unavailable")

    def test_timeout_and_execution_failure_are_unknown(self):
        for failure in [subprocess.TimeoutExpired("apksigner", 20), OSError("unavailable")]:
            with self.subTest(failure=failure), tempfile.NamedTemporaryFile() as apk, mock.patch.object(certificates, "resolve_apksigner", return_value=Path("/sdk/apksigner")), mock.patch.object(certificates.subprocess, "run", side_effect=failure):
                self.assertEqual(certificates.extract_signing_certificates(apk.name)["status"], "unknown")

    def test_same_certificate_different_signature_blob_is_not_certificate_change(self):
        with tempfile.TemporaryDirectory() as directory:
            left, right = Path(directory) / "a.apk", Path(directory) / "b.apk"
            for path, blob in [(left, b"signed-content-A"), (right, b"signed-content-B")]:
                with zipfile.ZipFile(path, "w") as archive:
                    archive.writestr("META-INF/CERT.RSA", blob)
            self.assertNotEqual(extract_apk_signature_hash(left), extract_apk_signature_hash(right))
            with mock.patch.object(packaging_evidence, "extract_signing_certificates", return_value={"status": "verified", "sha256s": ["a" * 64], "reason": None}):
                fields = packaging_evidence.build_packaging_evidence_fields(left, right)
            self.assertFalse(fields["signing_certificate_delta"])
            self.assertEqual(fields["signing_certificate_comparison_status"], "equal")
            self.assertEqual(fields["left_signing_certificate_sha256"], "a" * 64)
            self.assertFalse(fields["packaging_score_included"])
            self.assertEqual(fields["packaging_score_effect"], "none")

    def test_changed_signer_set_and_unknown_do_not_collapse(self):
        verified = {"status": "verified", "sha256s": ["a" * 64], "reason": None}
        for right, comparison, changed in [
            ({"status": "verified", "sha256s": ["b" * 64], "reason": None}, "changed", True),
            ({"status": "verified", "sha256s": ["a" * 64, "b" * 64], "reason": None}, "changed", True),
            ({"status": "unknown", "sha256s": [], "reason": "verification_failed"}, "unknown", False),
        ]:
            with self.subTest(comparison=comparison), mock.patch.object(packaging_evidence, "extract_signing_certificates", side_effect=[verified, right]):
                fields = packaging_evidence.build_packaging_evidence_fields(None, None)
                self.assertEqual(fields["signing_certificate_delta"], changed)
                self.assertEqual(fields["signing_certificate_comparison_status"], comparison)
                self.assertEqual(fields["right_signing_certificate_sha256"], right["sha256s"][0] if len(right["sha256s"]) == 1 else None)


@unittest.skipUnless(certificates.resolve_apksigner(), "Android SDK apksigner is unavailable")
class RealApksignerTests(unittest.TestCase):
    """Small generated fixtures exercise v1/v2/v3 and multiple signers end to end."""

    @classmethod
    def setUpClass(cls):
        from datetime import datetime, timedelta
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID

        cls.directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.directory.cleanup)
        cls.root = Path(cls.directory.name)
        cls.identities = []
        for index in range(2):
            key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test-signer-" + str(index))])
            now = datetime.utcnow()
            cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                    .public_key(key.public_key()).serial_number(index + 1)
                    .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=30))
                    .sign(key, hashes.SHA256()))
            key_path, cert_path = cls.root / (str(index) + ".pk8"), cls.root / (str(index) + ".pem")
            key_path.write_bytes(key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
            cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
            cls.identities.append((key_path, cert_path, cert.fingerprint(hashes.SHA256()).hex()))

    def signed_apk(self, name, scheme, signers=(0,), payload=b"original"):
        unsigned, signed = self.root / (name + "-unsigned.apk"), self.root / (name + ".apk")
        with zipfile.ZipFile(unsigned, "w") as archive:
            archive.writestr("AndroidManifest.xml", b"<manifest package='example.test'/>")
            archive.writestr("assets/data", payload)
        command = [str(certificates.resolve_apksigner()), "sign", "--min-sdk-version", "23",
                   "--v1-signing-enabled", str(scheme == 1).lower(),
                   "--v2-signing-enabled", str(scheme == 2).lower(),
                   "--v3-signing-enabled", str(scheme == 3).lower(),
                   "--v4-signing-enabled", "false", "--out", str(signed)]
        for offset, index in enumerate(signers):
            if offset:
                command.append("--next-signer")
            key, cert, _ = self.identities[index]
            command += ["--key", str(key), "--cert", str(cert)]
        completed = subprocess.run(command + [str(unsigned)], capture_output=True, text=True, timeout=20)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return signed

    def test_v1_v2_v3_actual_der_fingerprint(self):
        for scheme in [1, 2, 3]:
            with self.subTest(scheme=scheme):
                apk = self.signed_apk("scheme-" + str(scheme), scheme)
                result = certificates.extract_signing_certificates(apk)
                self.assertEqual(result["status"], "verified", result)
                self.assertEqual(result["sha256s"], [self.identities[0][2]])

    def test_real_same_certificate_with_changed_signature_and_actual_replacement(self):
        left = self.signed_apk("left", 1)
        right = self.signed_apk("changed-data", 1, payload=b"changed")
        replacement = self.signed_apk("changed-certificate", 1, signers=(1,))
        self.assertNotEqual(extract_apk_signature_hash(left), extract_apk_signature_hash(right))
        fields = packaging_evidence.build_packaging_evidence_fields(left, right)
        self.assertEqual(fields["signing_certificate_comparison_status"], "equal")
        self.assertFalse(fields["signing_certificate_delta"])
        fields = packaging_evidence.build_packaging_evidence_fields(left, replacement)
        self.assertEqual(fields["signing_certificate_comparison_status"], "changed")
        self.assertTrue(fields["signing_certificate_delta"])

    def test_real_multiple_signers(self):
        for scheme in [1, 2]:
            with self.subTest(scheme=scheme):
                apk = self.signed_apk("multi-" + str(scheme), scheme, signers=(0, 1))
                result = certificates.extract_signing_certificates(apk)
                self.assertEqual(result["sha256s"], sorted(identity[2] for identity in self.identities), result)

    def test_real_corrupted_signed_content_is_unknown(self):
        apk = self.signed_apk("invalid", 1)
        with zipfile.ZipFile(apk, "a") as archive:
            archive.writestr("assets/unsigned-addition", b"not signed")
        result = certificates.extract_signing_certificates(apk)
        self.assertEqual(result["status"], "unknown", result)
        self.assertEqual(result["sha256s"], [])


if __name__ == "__main__":
    unittest.main()
