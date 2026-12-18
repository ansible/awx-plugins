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


Azure Key Vault OIDC setup
--------------------------

The **Microsoft Azure Key Vault (OIDC)** credential lets an Ansible
Automation Platform job look up a secret without storing an Azure client
secret. The platform issues a workload identity token for the job; the
lookup exchanges it with Microsoft Entra ID for an access token and uses
that token to read the secret from Azure Key Vault.

This example creates an Entra application with a federated identity
credential for one job template, grants it access to a vault, and links
a credential field to a secret in that vault. It uses Azure Public Cloud.

Before you begin
~~~~~~~~~~~~~~~~

You need:

* An Ansible Automation Platform deployment with workload identity enabled,
  the Azure Key Vault OIDC credential plugin installed, and a job template
  you can launch.
* An OIDC issuer reachable by Microsoft Entra ID over public HTTPS with a
  trusted certificate. Entra must be able to fetch the discovery document
  and the JSON Web Key Set (JWKS) identified by its ``jwks_uri``. The
  gateway must issue RS256 tokens with a ``kid`` matching a published key.
* An Azure subscription and the Azure CLI, signed in to the intended
  tenant. The account must be able to create the resource group and vault,
  register an application, create its service principal and federated
  credential, and assign the Key Vault Secrets User role.
* An existing secret in the vault, or an authorized administrator who can
  create one. The role granted to the application below reads secrets; it
  does not grant permission to create them.

The federated credential matches the token's issuer, subject and audience
exactly. The example subject uses the organization and job template names;
renaming either requires updating the trust in Entra. Limit who can change
those names and the job template, and configure a separate trust for each
template that needs access. See `Claims for workload identity`_.

Choose values for the following variables in a shell. Replace the examples
with your own values; the vault name must be globally unique. Copy the issuer
and subject from your platform's workload identity claims, including the exact
issuer path and any trailing slash. The subject format shown here is an
example for an automation job:

.. code-block:: console

   $ export SUBSCRIPTION_ID='your-subscription-id'
   $ export RESOURCE_GROUP='aap-keyvault-rg'
   $ export LOCATION='eastus'
   $ export VAULT_NAME='your-unique-vault-name'
   $ export APP_NAME='aap-keyvault-reader'
   $ export AAP_ISSUER='https://aap.example.com/o/'
   $ export AAP_SUBJECT='workload_type:aap_controller_automation_job:organization:ExampleOrg:job_template:ExampleTemplate'
   $ export VAULT_URL="https://${VAULT_NAME}.vault.azure.net"
   $ az account set --subscription "$SUBSCRIPTION_ID"

Check the discovery document from a network outside the platform. Its
``issuer`` must match ``AAP_ISSUER`` exactly, and Entra must be able to
reach the published ``jwks_uri``:

.. code-block:: console

   $ curl --fail --show-error "${AAP_ISSUER%/}/.well-known/openid-configuration"

Create the Azure resources
~~~~~~~~~~~~~~~~~~~~~~~~~~

The following Azure CLI commands create new resources. They are an example,
not a command to rerun against existing resources: in particular, rerunning
the application creation can create a second app registration. If you use an
existing vault, check its authorization model before changing it; switching
from access policies to Azure RBAC invalidates the existing access policies.
See `Key Vault RBAC guidance`_.

1. Create a resource group and a vault using Azure RBAC for data access:

   .. code-block:: console

      $ az group create --name "$RESOURCE_GROUP" --location "$LOCATION"
      $ az keyvault create \
          --name "$VAULT_NAME" \
          --resource-group "$RESOURCE_GROUP" \
          --location "$LOCATION" \
          --enable-rbac-authorization true

2. Create an application and its service principal. Save the application
   (client) ID for the platform credential; the application object ID and
   service principal object ID are different values:

   .. code-block:: console

      $ APP_ID=$(az ad app create --display-name "$APP_NAME" --query appId -o tsv)
      $ APP_OBJECT_ID=$(az ad app show --id "$APP_ID" --query id -o tsv)
      $ SP_OBJECT_ID=$(az ad sp create --id "$APP_ID" --query id -o tsv)
      $ TENANT_ID=$(az account show --query tenantId -o tsv)

3. Create the federated identity credential on the application. The
   platform uses the external credential's vault URL as the workload
   token audience; use that same value in ``audiences``. This differs
   from Microsoft's generally recommended ``api://AzureADTokenExchange``
   audience. Entra must accept the actual audience in the issued token.

   The following command writes ``credential.json`` in the current
   directory and replaces any file with that name:

   .. code-block:: console

      $ cat > credential.json <<EOF
      {
        "name": "aap-keyvault",
        "issuer": "$AAP_ISSUER",
        "subject": "$AAP_SUBJECT",
        "audiences": ["$VAULT_URL"]
      }
      EOF

   Check the file before creating the credential. If a value contains a
   double quote or backslash, escape it for JSON in ``credential.json``.

   .. code-block:: console

      $ az ad app federated-credential create \
          --id "$APP_OBJECT_ID" --parameters credential.json

   Verify the stored values with:

   .. code-block:: console

      $ az ad app federated-credential list --id "$APP_OBJECT_ID" -o json

4. Grant the service principal **Key Vault Secrets User** on this vault:

   .. code-block:: console

      $ VAULT_ID=$(az keyvault show --name "$VAULT_NAME" --resource-group "$RESOURCE_GROUP" --query id -o tsv)
      $ az role assignment create \
          --assignee-object-id "$SP_OBJECT_ID" \
          --assignee-principal-type ServicePrincipal \
          --role 'Key Vault Secrets User' \
          --scope "$VAULT_ID"

   This vault-scoped assignment permits the application to read secret
   contents in the vault. Use a dedicated vault or a narrower scope if
   appropriate for your security model. Role assignments and federated
   credentials can take time to propagate.

5. Have an authorized administrator create the secret in the vault if it
   does not already exist. Record its **name**, not its value, for the
   platform setup.

Alternative: provision with Ansible
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The following playbook performs the same Azure setup. Install the
``azure.azcollection`` collection and its Python requirements on the host
running the playbook, and sign in with ``az login`` first. The playbook also
requires the Azure CLI: the collection's federated identity credential module
manages user-assigned identities, whereas this example creates the credential
on an application registration. See the `Azure collection documentation`_
and Microsoft's `federated credential documentation`_. The module options
shown here are documented for ``azure.azcollection`` 4.3.0.

Replace the variable values before running it. Make sure the Azure CLI's
selected subscription and tenant match ``subscription_id`` and
``tenant_id``. The first run creates an application when ``existing_app_id``
is empty. Save the returned client ID and set ``existing_app_id`` to it on
subsequent runs to avoid creating another application. A pre-existing
federated credential with the same name must
match the supplied issuer, subject and audience; otherwise the playbook stops
instead of changing it. This example has not been run against a live Azure
subscription.

.. literalinclude:: _static/samples/azure-keyvault-oidc-setup.yml
   :language: yaml

Save the playbook, for example as ``azure-keyvault-oidc.yml``, and run it
from the host where the collection and its dependencies are installed:

.. code-block:: console

   $ az account set --subscription "$SUBSCRIPTION_ID"
   $ ansible-playbook azure-keyvault-oidc.yml

Configure Ansible Automation Platform
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

1. Create an external credential named, for example, **Azure Key Vault**.
   Choose the organization and select **Microsoft Azure Key Vault (OIDC)**
   as the credential type. Enter:

   * **Vault URL (DNS Name)**: ``VAULT_URL`` from the Azure setup.
   * **Client ID**: the application (client) ID, ``APP_ID``.
   * **Tenant ID**: ``TENANT_ID``.

   The workload identity token is populated internally by the platform; do
   not enter a static client secret.

2. Create a custom credential type, for example **KeyVaultSecret**, to make
   the looked-up value available to a job. Its input configuration can be:

   .. literalinclude:: _static/samples/azure-keyvault-credential-inputs.yml
      :language: yaml

   Set its injector configuration to:

   .. literalinclude:: _static/samples/azure-keyvault-credential-injectors.yml
      :language: yaml

   The environment variable contains the secret at job runtime. Avoid
   printing it or placing it in job output; use ``no_log: true`` on tasks
   that handle it.

3. Create a credential of type **KeyVaultSecret**. In its **KeyName** field,
   select the key icon, choose the **Azure Key Vault** external credential,
   and enter the Key Vault **Secret Name**. Supply **Secret Version** only
   when you need a particular version; otherwise the latest version is used.
   Save the link and the credential. See
   :ref:`linking credential fields <ag_credential_plugins_link_step>`.

4. Attach the **KeyVaultSecret** credential to the job template named in
   ``AAP_SUBJECT`` and launch the job. The job can read the value from
   ``KEYNAME``. A successful secret lookup occurs before the playbook runs.

   For an initial check with a nonempty secret, you can use this playbook:

   .. literalinclude:: _static/samples/azure-keyvault-oidc-check.yml
      :language: yaml

Troubleshooting
~~~~~~~~~~~~~~~

* **Azure workload identity authentication failed**: compare the actual
  token issuer, subject and audience with the federated credential, including
  case, path and trailing slashes. Confirm that the issuer and JWKS are
  reachable from Entra, that the token is signed with RS256 and its ``kid``
  identifies a published key, and that the token has not expired. Allow time
  for a new federated credential to propagate.
* **Access to the Azure Key Vault secret was denied**: confirm the vault uses
  Azure RBAC, the role is assigned to the service principal at the intended
  scope, and the controller can reach the vault. Allow time for RBAC changes
  to propagate.
* **Azure Key Vault secret or version was not found**: check the vault URL,
  secret name and optional version.

An Entra error response may contain diagnostic or identifying information.
Treat job output and logs containing such responses as sensitive. Do not
share workload identity tokens or access tokens when requesting help.

.. _`Claims for workload identity`: https://docs.redhat.com/en/documentation/red_hat_ansible_automation_platform/2.7/whats_new-claims_for_workload_identity
.. _`Key Vault RBAC guidance`: https://learn.microsoft.com/en-us/azure/key-vault/general/rbac-guide
.. _`Azure collection documentation`: https://docs.ansible.com/projects/ansible/latest/collections/azure/azcollection/index.html
.. _`federated credential documentation`: https://learn.microsoft.com/en-us/entra/workload-id/workload-identity-federation-create-trust
