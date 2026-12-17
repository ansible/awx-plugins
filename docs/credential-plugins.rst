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

Before you begin
~~~~~~~~~~~~~~~~

The setup is a round trip between Google Cloud and the platform: the
credential needs values from Google Cloud, and the Google Cloud provider
needs values that the platform only reveals once the credential exists.
Follow the four steps below in order, and write down the values each step
asks you to save.

You need:

- The ``gcloud`` CLI, authenticated with the Workload Identity Pool Admin
  and Service Account Admin roles on the projects involved. See the
  `Workload Identity Federation overview`_.
- A platform whose OIDC issuer is reachable by Google over public HTTPS,
  has a publicly trusted certificate, and serves OIDC discovery. Uploading
  keys to the provider is not supported: Google reads the platform's keys
  from the issuer, so key rotation needs no action.
- A job template you can launch, in the organization whose jobs will read
  the secrets.

The commands below use shell variables so that you can copy and paste
them. Export the ones you choose now, and export them again if you
continue in a new shell:

.. code-block:: console

    $ export FEDERATION_PROJECT_ID=my-federation-project
    $ export SECRETS_PROJECT_ID=my-secrets-project
    $ export POOL_ID=aap-pool
    $ export PROVIDER_ID=aap-provider
    $ export SA_NAME=aap-secret-reader

``POOL_ID`` and ``PROVIDER_ID`` are 4 to 32 characters of lowercase
letters, digits and hyphens, cannot start with ``gcp-``, and cannot be
changed after creation. Prefer a dedicated project for the federation
(``FEDERATION_PROJECT_ID``), separate from the project holding the
secrets (``SECRETS_PROJECT_ID``).

Step 1: Create the pool and the service account in Google Cloud
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

1. Get the federation project **number**, which is not the project ID:

   .. code-block:: console

       $ export PROJECT_NUMBER=$(gcloud projects describe "$FEDERATION_PROJECT_ID" --format='value(projectNumber)')

2. Enable the APIs:

   .. code-block:: console

       $ gcloud services enable \
           iam.googleapis.com \
           cloudresourcemanager.googleapis.com \
           iamcredentials.googleapis.com \
           sts.googleapis.com \
           --project="$FEDERATION_PROJECT_ID"
       $ gcloud services enable secretmanager.googleapis.com \
           --project="$SECRETS_PROJECT_ID"

3. Create the workload identity pool. Google recommends one provider per
   pool:

   .. code-block:: console

       $ gcloud iam workload-identity-pools create "$POOL_ID" \
           --location=global \
           --project="$FEDERATION_PROJECT_ID"

4. Create a dedicated service account in the project that holds the
   secrets:

   .. code-block:: console

       $ gcloud iam service-accounts create "$SA_NAME" \
           --project="$SECRETS_PROJECT_ID"
       $ export SA_EMAIL="$SA_NAME@$SECRETS_PROJECT_ID.iam.gserviceaccount.com"

5. Let the service account read each secret it should serve. Replace
   ``SECRET_ID`` with the ID of an existing secret in
   ``SECRETS_PROJECT_ID``: the short name that identifies the secret in
   that project, such as ``my-password``, not the full resource name
   ``projects/.../secrets/my-password``. An ID has up to 255 characters:
   letters, digits, hyphens and underscores. It is the same value you
   later enter as the **Secret Name** when linking a credential field.
   List the existing secrets in the ``NAME`` column of the output of
   ``gcloud secrets list --project="$SECRETS_PROJECT_ID"``, and create
   the secret first if it does not exist yet. Repeat the command for
   each secret:

   .. code-block:: console

       $ export SECRET_ID=my-password
       $ gcloud secrets add-iam-policy-binding $SECRET_ID \
           --project="$SECRETS_PROJECT_ID" \
           --member="serviceAccount:$SA_EMAIL" \
           --role=roles/secretmanager.secretAccessor

**Save these values**: ``PROJECT_NUMBER``, ``POOL_ID``, ``PROVIDER_ID``,
``SA_EMAIL`` and ``SECRETS_PROJECT_ID``.

Step 2: Create the credential in Ansible Automation Platform
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

1. Create an external credential with the credential type
   **Google Cloud Secret Manager Lookup (OIDC)** and fill its fields:

   - **Workload Identity Pool Provider URL**: the provider URL, built from
     the values you saved in step 1:
     ``https://iam.googleapis.com/projects/PROJECT_NUMBER/locations/global/workloadIdentityPools/POOL_ID/providers/PROVIDER_ID``.
     Use the project **number**. The provider does not exist yet, which is
     expected. The platform uses this URL as the audience of the JWT.
   - **Service Account Email**: ``SA_EMAIL``.
   - **Secret Manager Project**: ``SECRETS_PROJECT_ID``.

   The **Workload Identity Token** field is internal: the platform
   fills it at run time.

2. Run the workload identity **Test** action on this credential through
   the API. The test needs the ID of a job template you can launch, which
   it passes as the ``job_template_id`` metadata value, and the test
   dialog of the user interface does not offer a field for it: without it
   the dialog only reports **Bad Request**. Create a personal access token,
   take the credential ID from the credential's address in the user
   interface, and run:

   .. code-block:: console

       $ export AAP_URL=https://aap.example.com
       $ export AAP_TOKEN=YOUR_TOKEN
       $ export CREDENTIAL_ID=CREDENTIAL_ID_VALUE
       $ export TEMPLATE_ID=JOB_TEMPLATE_ID_VALUE
       $ curl --silent --show-error --request POST \
           --header "Authorization: Bearer $AAP_TOKEN" \
           --header "Content-Type: application/json" \
           --data @- "$AAP_URL/api/controller/v2/credentials/$CREDENTIAL_ID/test/" <<EOF
       {"metadata": {"secret_name": "any-secret", "job_template_id": "$TEMPLATE_ID"}}
       EOF

   The test fails with **Could not obtain a Google access token**, because
   the provider does not exist yet. That is expected: the JSON response
   carries the error in ``detail``, and the JWT payload the platform sends
   in ``details.sent_jwt_payload``.

**Save these values** from ``sent_jwt_payload``: ``iss`` (the issuer),
``aap_controller_organization_id`` and
``aap_controller_job_template_id``.

.. note::

    The test sends a subset of the claims a real job carries: the
    organization, project and job template names and IDs, and the playbook
    name. It does not carry job claims such as ``aap_controller_job_id``.
    Google rejects a token when the attribute mapping references a claim
    the token lacks, so build the mapping only from claims that both the
    test and real jobs carry, as step 3 does.

Step 3: Create the provider and grant impersonation in Google Cloud
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The provider's attribute condition decides which jobs may federate at all,
and the binding on the service account decides which of those may
impersonate it. Choose the scope that fits, and use its commands in the
steps below:

- **One organization**: every job launched in one platform organization
  may impersonate the service account.
- **One job template**: only jobs of a specific job template may
  impersonate the service account. Jobs without a job template, such as
  project updates, are rejected.

1. Export the values you saved:

   .. code-block:: console

       $ export ISSUER_URI=ISS_VALUE
       $ export ORG_ID=ORGANIZATION_ID_VALUE
       $ export TEMPLATE_ID=JOB_TEMPLATE_ID_VALUE

   ``TEMPLATE_ID`` is only used for the job template scope.

   Copy ``iss`` exactly as it appears, including any path and trailing
   slash: Google matches the provider's issuer URI against it. Then check
   from a machine outside your network that the discovery document is
   served over public HTTPS, and that its ``issuer`` value equals ``iss``
   and its ``jwks_uri`` is reachable too:

   .. code-block:: console

       $ curl --silent "${ISSUER_URI%/}/.well-known/openid-configuration"

2. Create the provider. Leave ``--allowed-audiences`` unset so that the
   default audience, the provider URL, applies: other audiences are not
   supported by this lookup.

   For the organization scope:

   .. code-block:: console

       $ gcloud iam workload-identity-pools providers create-oidc "$PROVIDER_ID" \
           --location=global \
           --project="$FEDERATION_PROJECT_ID" \
           --workload-identity-pool="$POOL_ID" \
           --issuer-uri="$ISSUER_URI" \
           --attribute-mapping="google.subject='org-'+string(assertion.aap_controller_organization_id),attribute.aap_org_id=string(assertion.aap_controller_organization_id)" \
           --attribute-condition="string(assertion.aap_controller_organization_id)=='$ORG_ID'"

   For the job template scope:

   .. code-block:: console

       $ gcloud iam workload-identity-pools providers create-oidc "$PROVIDER_ID" \
           --location=global \
           --project="$FEDERATION_PROJECT_ID" \
           --workload-identity-pool="$POOL_ID" \
           --issuer-uri="$ISSUER_URI" \
           --attribute-mapping="google.subject='org-'+string(assertion.aap_controller_organization_id)+'-jt-'+string(assertion.aap_controller_job_template_id),attribute.aap_org_id=string(assertion.aap_controller_organization_id),attribute.aap_job_template_id=string(assertion.aap_controller_job_template_id)" \
           --attribute-condition="string(assertion.aap_controller_organization_id)=='$ORG_ID'"

   The platform sends IDs as numbers, so the mapping converts them with
   ``string()``.

3. Check what Google stored. The ``state`` must be ``ACTIVE``, the
   ``name`` must equal the path of the URL you entered in step 2 after
   ``https://iam.googleapis.com/``, and the ``attributeCondition`` must
   hold your organization ID, which is the value of ``ORG_ID``. A condition
   with another ID rejects every token from your organization:

   .. code-block:: console

       $ gcloud iam workload-identity-pools providers describe "$PROVIDER_ID" \
           --location=global \
           --project="$FEDERATION_PROJECT_ID" \
           --workload-identity-pool="$POOL_ID" \
           --format="json(name,state,oidc,attributeMapping,attributeCondition)"

   If a value is wrong, correct it with ``update-oidc`` and the same
   ``--attribute-condition``, ``--attribute-mapping`` or ``--issuer-uri``
   flag, instead of creating the provider again.

4. Let the federated jobs impersonate the service account, by granting the
   Workload Identity User role to the attribute you mapped rather than to
   the whole pool.

   For the organization scope:

   .. code-block:: console

       $ gcloud iam service-accounts add-iam-policy-binding "$SA_EMAIL" \
           --role=roles/iam.workloadIdentityUser \
           --member="principalSet://iam.googleapis.com/projects/$PROJECT_NUMBER/locations/global/workloadIdentityPools/$POOL_ID/attribute.aap_org_id/$ORG_ID"

   For the job template scope:

   .. code-block:: console

       $ gcloud iam service-accounts add-iam-policy-binding "$SA_EMAIL" \
           --role=roles/iam.workloadIdentityUser \
           --member="principalSet://iam.googleapis.com/projects/$PROJECT_NUMBER/locations/global/workloadIdentityPools/$POOL_ID/attribute.aap_job_template_id/$TEMPLATE_ID"

   To allow more job templates, bind each one, or use one service account
   per job template.

   Check the result: the ``members`` of the
   ``roles/iam.workloadIdentityUser`` binding must end in the same ID
   that the provider's condition holds.

   .. code-block:: console

       $ gcloud iam service-accounts get-iam-policy "$SA_EMAIL" \
           --project="$SECRETS_PROJECT_ID"

.. warning::

    Do not map ``google.subject`` from the token's ``sub`` claim: it is
    built from mutable organization and job template names, and it can
    exceed the 127-byte limit that ``google.subject`` allows. Restrict who
    can edit the provider and its attribute mapping: they decide which jobs
    may federate. See `Configure Workload Identity Federation with OIDC`_
    for the mapping and condition syntax.

.. note::

    These mappings have not yet been validated against a token issued by a
    real platform gateway.

Step 4: Verify and use the credential in Ansible Automation Platform
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

1. Run the same API call as in step 2 again, with the name of a secret
   the service account can read as ``secret_name``. It now succeeds with
   HTTP status 202, and the response still carries
   ``details.sent_jwt_payload``.

2. In the target credential, link the input fields to the external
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
  to read OIDC discovery and the JSON Web Key Set. Google picks up
  signing key rotation from the issuer on its own.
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

- **Bad Request** with no further detail, in the user interface test
  dialog: the interface hides the response body. The reason is the
  ``detail`` value of the response, which you can read by running the
  test through the API as in step 2 of the setup, or in the **Network**
  tab of your browser's developer tools, on the response of the
  ``POST`` to ``.../credentials/CREDENTIAL_ID/test/``. **Job template ID is
  required.** means the request carried no ``job_template_id``.
- **Invalid field value** messages: the value does not match the form
  the field's help text shows. Copy the provider URL from the pool
  provider's settings and check the project number.
- **Could not obtain a Google access token**: Google rejected the
  exchange. Check that the provider URL matches the credential's
  **Workload Identity Pool Provider URL** exactly, that the issuer is
  reachable and the audience matches, that the workload identity token
  is not expired (for example, because of clock skew), that the
  attribute mapping only references claims the job carries (a job
  without a job template has no ``aap_controller_job_template_id``),
  that the attribute condition accepts the job, and that the Workload
  Identity User binding exists for the mapped attributes.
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
