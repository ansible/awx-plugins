.. _ug_credential_plugins:

Secret Management System
========================

.. index::
   single: credentials
   pair: credential; plugins
   pair: secret management; credential

Users and admins upload machine and cloud credentials so that automation can access machines and external services on their behalf. By default, sensitive credential values (such as SSH passwords, SSH private keys, API tokens for cloud services) are stored in the database after being encrypted. With external credentials backed by credential plugins, you can map credential fields (like a password or an SSH Private key) to values stored in a secret management system instead of providing them to AWX directly. AWX currently provides the ability for users to create their own credential plugins.

These external secret values will be fetched prior to running a playbook that needs them.

Configure and link secret lookups
---------------------------------

When configuring AWX to pull a secret from a 3rd-party system, it is in essence linking credential fields to external systems. To link a credential field to a value stored in an external system, select the external credential corresponding to that system and provide metadata to look up the desired value. The metadata input fields are part of the external credential type definition of the source credential.

AWX provides a credential plugin interface for developers, integrators, admins, and power-users with the ability to add new external credential types to extend it to support other secret management systems. For more detail, see the `development docs for credential plugins`_.

.. _`development docs for credential plugins`: https://github.com/ansible/awx/blob/devel/docs/credentials/credential_plugins.md


Use the AWX User Interface to configure and use each of the supported 3-party secret management systems.

1. First, create an external credential for authenticating with the secret management system. See :ref:`ug_credentials_add`. At minimum, provide a name for the external credential and select your desired secret lookup from the :guilabel:`Credential Type` drop-down menu.


2. Navigate to the credential form of the target credential and link one or more input fields to the external credential along with metadata for locating the secret in the external system. In this example, the *Demo Credential* is the target credential.

.. _ag_credential_plugins_link_step:

3. For any of the fields below the **Type Details** area that you want to link to the external credential, click the |key| button of the input field. You are prompted to set the input source to use to retrieve your secret information.

.. |key| image:: _static/images/key-mgmt-button.png
   :alt: Icon for managing external credentials

4. Select the credential you want to link to, and enter the :guilabel:`Metadata` of the input source. Metadata is specific to the input source you select.

5. Click :guilabel:`Test` to verify connection to the secret management system. If the lookup is unsuccessful, an error message with a noted exception displays.

6. When done, click :guilabel:`OK`. This closes the prompt window and returns you to the Details screen of your target credential. **Repeat these steps**, starting with :ref:`step 3 above <ag_credential_plugins_link_step>` to complete the remaining input fields for the target credential. By linking the information in this manner, AWX retrieves sensitive information, such as username, password, keys, certificates, and tokens from the 3rd-party management systems and populates that data into the remaining fields of the target credential form.

7. If necessary, supply any information manually for those fields that do not use linking as a way of retrieving sensitive information.

8. Click :guilabel:`Save` when done.


Google Cloud Secret Manager OIDC setup
--------------------------------------

This lookup fetches a secret from Google Cloud Secret Manager using an
OpenID Connect (OIDC) workload identity token issued by your Ansible
Automation Platform at job launch time. No static Google credentials are
stored anywhere: at each lookup, the platform-issued token is exchanged
for short-lived federated credentials that impersonate a service account
for a single read of one secret version.

.. note::

    This credential type is available on deployments with the workload
    identity feature enabled; upstream AWX does not load it.

Google Cloud setup
~~~~~~~~~~~~~~~~~~

1. Prefer a dedicated project for workload identity federation, separate
   from the projects holding the secrets, and enable the Identity and
   Access Management (IAM), Security Token Service, Service Account
   Credentials, Resource Manager and Secret Manager APIs on it. See the
   `Workload Identity Federation overview`_.

2. Create a workload identity pool in that project:

   .. code-block:: console

       $ gcloud iam workload-identity-pools create POOL_ID \
           --location=global \
           --project=FEDERATION_PROJECT_ID

3. Create an OIDC provider for the pool. Google recommends one
   provider per pool. The issuer URI must be your platform's OIDC
   authorization root, reachable by Google over public HTTPS, with a
   publicly trusted certificate, and must serve OIDC discovery. Leave ``--allowed-audiences``
   unset so that the default audience, the provider URL, applies
   (or make sure the list includes that URL; other audiences are not
   supported by this lookup):

   .. code-block:: console

       $ gcloud iam workload-identity-pools providers create-oidc PROVIDER_ID \
           --location=global \
           --workload-identity-pool=POOL_ID \
           --issuer-uri=ISSUER_URI \
           --attribute-mapping=ATTRIBUTE_MAPPING

   If your platform's issuer is not reachable over public HTTPS, or its
   certificate is not publicly trusted, upload the platform's JSON Web
   Key Set with ``--jwk-json-path`` instead; see the rotation caveat
   below.

4. Define an attribute mapping that decides which jobs may federate, and
   an attribute condition that restricts them. Do not map
   ``google.subject`` from the token's ``sub`` claim: it is built from
   mutable organization and job template names, and it can exceed the
   127-byte limit that ``google.subject`` allows. Build mappings from
   identifier claims instead, such as
   ``aap_controller_organization_id`` and
   ``aap_controller_job_template_id``, and add custom ``attribute.*``
   entries to bind and filter on. Restrict who can edit the mapping and
   the provider: they decide which jobs may federate. The exact mapping
   expressions are documented with the provider settings in
   `Configure Workload Identity Federation with OIDC`_.

5. Let the service account be impersonated by the federated jobs.
   Grant the Workload Identity User role to the pool principals that
   should map to it. Use the federation project **number**, and grant
   only to the selected ``attribute.*`` values rather than the whole
   pool:

   .. code-block:: console

       $ gcloud iam service-accounts add-iam-policy-binding SA_EMAIL \
           --role=roles/iam.workloadIdentityUser \
           --member="principalSet://iam.googleapis.com/projects/PROJECT_NUMBER/locations/global/workloadIdentityPools/POOL_ID/attribute.ATTRIBUTE_NAME/ATTRIBUTE_VALUE"

6. Grant the service account the ``roles/secretmanager.secretAccessor``
   role on the secrets it should read, and keep it in the project that
   holds those secrets. Use a dedicated service account per application.

Ansible Automation Platform setup
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

1. Run the workload identity **Test** action on any credential of an
   OIDC-enabled type, such as HashiCorp Vault Secret Lookup (OIDC):
   the response details include the JWT payload
   (``sent_jwt_payload``) the platform will send, showing the real
   ``iss``, ``sub`` and claims to configure the provider from in step
   4 above.

2. Create an external credential with the credential type
   **Google Cloud Secret Manager Lookup (OIDC)** and fill its fields:

   - **Workload Identity Pool Provider URL**: the full provider
     resource name, in the form
     ``https://iam.googleapis.com/projects/PROJECT_NUMBER/locations/global/workloadIdentityPools/POOL_ID/providers/PROVIDER_ID``,
     using the federation project **number**, not the project ID.
     The platform uses this URL as the audience of the JWT.
   - **Service Account Email**: the existing service account to
     impersonate, for example
     ``my-sa@my-project-id.iam.gserviceaccount.com``.
   - **Secret Manager Project**: the project ID or project number
     holding the secrets to look up.

   The **Workload Identity Token** field is internal: the platform
   fills it at run time.

3. In the target credential, link the input fields to the external
   credential with the |key| button, following
   :ref:`steps 3 through 8 <ag_credential_plugins_link_step>` of the
   procedure above, and provide the metadata:

   - **Secret Name** (required): the secret ID under the project.
   - **Secret Version** (optional): a version number, a version
     alias, or ``latest``, which is the default when left empty.

Operational notes
~~~~~~~~~~~~~~~~~

- The controller must reach ``sts.googleapis.com``,
  ``iamcredentials.googleapis.com`` and ``secretmanager.googleapis.com``
  over HTTPS. The lookup uses the ``requests`` HTTP library, so the
  usual proxy and CA-bundle settings apply.
- Google must be able to reach the platform's issuer over public HTTPS
  to read OIDC discovery and the JSON Web Key Set, or the keys must be
  uploaded with ``--jwk-json-path``. Uploaded keys do not follow key
  rotation: re-upload them whenever the platform's signing key changes.
- Each lookup makes three Google API calls (one token exchange, one
  service account impersonation and one secret read), and the platform
  issues one workload identity token per input source, so a job with N
  linked secret fields makes 3N calls.
- The impersonated access token lives for one hour and is used once,
  immediately.
- The lookup reports failures with fixed, sanitized messages that do
  not echo Google responses. For the underlying causes, enable data
  access logs on the Security Token Service and IAM APIs in the
  federation project, as recommended in
  `Workload Identity Federation best practices`_.

Troubleshooting
~~~~~~~~~~~~~~~

- **Invalid field value** messages: the value does not match the form
  the field's help text shows. Copy the provider URL from the pool
  provider's settings and check the project number.
- **Could not obtain a Google access token**: Google rejected the
  exchange. Check that the provider URL matches the credential's
  **Workload Identity Pool Provider URL** exactly, that the issuer is
  reachable and the audience matches, that the workload identity token
  is not expired (for example, because of clock skew), that the
  attribute condition accepts the job, and that the Workload Identity
  User binding exists for the mapped attributes.
- **Could not access the secret**: the secret or the requested version
  does not exist in the configured project, the service account
  lacks the ``roles/secretmanager.secretAccessor`` role, or the
  controller cannot reach
  ``secretmanager.googleapis.com``.
- **The secret payload is not valid UTF-8 text**: binary payloads are
  not supported; move binary data to another secret.

The token exchange follows the `STS token exchange reference`_.

.. _`Workload Identity Federation overview`: https://docs.cloud.google.com/iam/docs/workload-identity-federation
.. _`Configure Workload Identity Federation with OIDC`: https://docs.cloud.google.com/iam/docs/workload-identity-federation-with-other-providers
.. _`Workload Identity Federation best practices`: https://docs.cloud.google.com/iam/docs/best-practices-for-using-workload-identity-federation
.. _`STS token exchange reference`: https://docs.cloud.google.com/iam/docs/reference/sts/rest/v1/TopLevel/token


Google Cloud Secret Manager setup
---------------------------------

This lookup fetches a secret from Google Cloud Secret Manager using the
contents of a Google Cloud service account JSON key stored in the
credential. No workload identity federation is needed: each lookup signs
a short-lived JWT with the key and uses it for a single read of one
secret version.

.. note::

    A service account key is a long-lived credential. Google recommends
    avoiding downloadable keys: wherever your Ansible Automation Platform
    deployment supports the workload identity feature, prefer the
    **Google Cloud Secret Manager Lookup (OIDC)** credential type
    described above. If you use this lookup, dedicate one service
    account to it, grant it the least privilege needed, and rotate its
    keys. This credential type is available on Ansible Automation
    Platform deployments; upstream AWX does not load it.

Google Cloud setup
~~~~~~~~~~~~~~~~~~

1. Enable the Secret Manager API on the project holding the secrets.
   See the `Secret Manager overview`_.

2. Create a dedicated service account in that project. Keep it
   single-purpose, do not reuse its keys across systems, and follow
   `Service account best practices`_.

3. Grant the service account the ``roles/secretmanager.secretAccessor``
   role on the secrets it should read.

4. Create a JSON key for the service account:

   .. code-block:: console

       $ gcloud iam service-accounts keys create KEY_FILE.json \
           --iam-account=SA_EMAIL \
           --key-file-type=json

   The key file is a long-lived credential: keep it out of version
   control, and rotate or delete it when it is no longer needed. See
   `Create and delete service account keys`_.

Ansible Automation Platform setup
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

1. Create an external credential with the credential type
   **Google Cloud Secret Manager Lookup** and fill its fields:

   - **Service Account JSON Key**: the full contents of the JSON key
     file, pasted unchanged. The value is stored encrypted.
   - **Secret Manager Project**: the project ID or project number
     holding the secrets to look up.

2. In the target credential, link the input fields to the external
   credential with the |key| button, following
   :ref:`steps 3 through 8 <ag_credential_plugins_link_step>` of the
   procedure above, and provide the metadata:

   - **Secret Name** (required): the secret ID under the project.
   - **Secret Version** (optional): a version number, a version
     alias, or ``latest``, which is the default when left empty.

Operational notes
~~~~~~~~~~~~~~~~~

- The controller must reach ``oauth2.googleapis.com`` and
  ``secretmanager.googleapis.com`` over HTTPS. The lookup uses the
  ``requests`` HTTP library, so the usual proxy and CA-bundle settings
  apply.
- At each lookup, the key is validated against Google's OAuth token
  endpoint by exchanging a JWT bearer assertion for a short-lived
  access token, before the secret is read. A deleted or disabled key
  fails at this step with a clear message.
- Each lookup makes two Google API calls (one token exchange and one
  secret read), so a job with N linked secret fields makes 2N calls.
- The lookup reports failures with fixed, sanitized messages that do
  not echo Google responses or the key.

Troubleshooting
~~~~~~~~~~~~~~~

- **Invalid field value** messages: the value does not match the form
  the field's help text shows. Paste the whole JSON key file, check
  the project ID or number, and use the secret ID, not the secret's
  full resource name.
- **Could not obtain a Google access token**: Google rejected the key
  or the exchange. Check that the key belongs to an active service
  account, that it has not been deleted or disabled, that the
  controller clock is correct, and that the controller can reach
  ``oauth2.googleapis.com``.
- **Could not access the secret**: the secret or the requested version
  does not exist in the configured project, the service account lacks
  the ``roles/secretmanager.secretAccessor`` role, or the controller
  cannot reach ``secretmanager.googleapis.com``.
- **The secret payload is not valid UTF-8 text**: binary payloads are
  not supported; move binary data to another secret.

.. _`Secret Manager overview`: https://docs.cloud.google.com/secret-manager/docs/overview
.. _`Service account best practices`: https://docs.cloud.google.com/iam/docs/best-practices-service-accounts
.. _`Create and delete service account keys`: https://docs.cloud.google.com/iam/docs/keys-create-delete
