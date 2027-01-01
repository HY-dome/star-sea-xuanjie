import base64, unittest
from mfa_security import MFAConfigurationError, decrypt_totp_secret, encrypt_totp_secret, generate_recovery_codes, generate_totp_secret, hash_recovery_code, provisioning_uri, totp_code, verify_recovery_code, verify_totp
class MFASecurityPrimitiveTests(unittest.TestCase):
    def setUp(self): self.key=base64.urlsafe_b64encode(b"mfa-test-key-material-32-bytes!!")
    def test_rfc6238_sha1_six_digit_vector(self):
        secret="GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
        self.assertEqual(totp_code(secret,59),"287082")
        self.assertTrue(verify_totp(secret,"287082",59))
        self.assertFalse(verify_totp(secret,"000000",59))
    def test_totp_clock_window_and_invalid_input(self):
        secret=generate_totp_secret(); now=1700000000
        self.assertTrue(verify_totp(secret,totp_code(secret,now),now))
        self.assertFalse(verify_totp(secret,"abc123",now))
        self.assertFalse(verify_totp(secret,"12345",now))
    def test_totp_secret_is_encrypted_at_rest(self):
        secret=generate_totp_secret(); encrypted=encrypt_totp_secret(secret,self.key)
        self.assertNotIn(secret,encrypted); self.assertEqual(decrypt_totp_secret(encrypted,self.key),secret)
    def test_wrong_key_cannot_decrypt_secret(self):
        encrypted=encrypt_totp_secret(generate_totp_secret(),self.key)
        with self.assertRaises(MFAConfigurationError): decrypt_totp_secret(encrypted,base64.urlsafe_b64encode(b"another-test-key-material-32bytes"))
    def test_missing_or_invalid_key_fails_closed(self):
        with self.assertRaises(MFAConfigurationError): encrypt_totp_secret(generate_totp_secret(),None)
        with self.assertRaises(MFAConfigurationError): encrypt_totp_secret(generate_totp_secret(),"not-a-fernet-key")
    def test_recovery_codes_are_hashed_and_verifiable(self):
        codes=generate_recovery_codes(); self.assertEqual(len(codes),10)
        encoded=hash_recovery_code(codes[0]); self.assertNotIn(codes[0],encoded)
        self.assertTrue(verify_recovery_code(codes[0],encoded))
        self.assertTrue(verify_recovery_code(codes[0].replace("-",""),encoded))
        self.assertFalse(verify_recovery_code(codes[1],encoded))
    def test_provisioning_uri_parameters(self):
        uri=provisioning_uri("ABCDEF123456","test.user")
        self.assertIn("otpauth://totp/",uri); self.assertIn("algorithm=SHA1",uri)
        self.assertIn("digits=6",uri); self.assertIn("period=30",uri)
if __name__=="__main__": unittest.main()
