# Workers on Proxmox VE

Each worker is a virtual machine (VM) on your own Proxmox host. `start` makes a linked clone of a template, which shares the template's disk and stores only what changes. `close` deletes the clone. This needs Proxmox VE 8.1 or newer, and Python 3.11 and `ssh` on your machine.

The scripts below are for one Proxmox host. Replace `9000`, `STORAGE` and `NODE` with a free VM ID, the storage for VM disks, and the host's node name.

## 1. Make the template

Start from a Debian or Ubuntu cloud image that is already a [cloud-init template](https://pve.proxmox.com/wiki/Cloud-Init_Support), here VM 8000. On the Proxmox host:

```sh
qm clone 8000 9000 --name pool-template --full
qm set 9000 --ciuser agent --sshkeys worker.pub --ipconfig0 ip=dhcp --agent enabled=1 --cores 4 --memory 4096
qm start 9000
```

`worker.pub` is the SSH public key of the machine that runs boat-pool. Log in to the VM as `agent` and install the tools. Review the [T3 installer](https://t3.codes/install.sh) before running it.

```sh
sudo apt-get update && sudo apt-get install -y git python3 curl qemu-guest-agent
curl -fsSL https://t3.codes/install.sh -o /tmp/install-t3.sh && sh /tmp/install-t3.sh
~/.local/bin/t3 --version
```

Install the agents that you want, such as Codex or Claude Code. **Do not start T3 Code here**: every worker needs its own T3 identity.

Proxmox has no store for agent logins, unlike Boat. Sign in on each worker, or sign in once in this template. With the second choice, every worker can read that login, so treat the template as a secret.

Then clear the VM's identity. Without this, clones can get the same IP address.

```sh
sudo cloud-init clean --logs --machine-id && sudo poweroff
```

On the Proxmox host, turn the VM into a template:

```sh
qm template 9000
```

## 2. Give boat-pool a limited login

A Proxmox pool is a named group of VMs that can carry permissions. This login controls the VMs in its own pool, and can only copy the template. On the Proxmox host:

```sh
pveum pool add boat-pool
pveum user add boat-pool@pve
pveum acl modify /pool/boat-pool --users boat-pool@pve --roles PVEVMAdmin,PVEPoolUser
pveum acl modify /vms/9000 --users boat-pool@pve --roles PVETemplateUser
pveum acl modify /storage/STORAGE --users boat-pool@pve --roles PVEDatastoreUser
pveum acl modify /sdn/zones/localnetwork --users boat-pool@pve --roles PVESDNUser
pveum user token add boat-pool@pve worker --privsep 0
```

The last command shows the token value once.

## 3. Configure your machine

Write `~/.config/boat-pool/proxmox.json` with mode 0600 in a directory with mode 0700.

```json
{
  "url": "https://proxmox.example:8006",
  "node": "NODE",
  "token": "boat-pool@pve!worker=TOKEN_VALUE",
  "pool": "boat-pool",
  "user": "agent",
  "environments": {
    "pool-workers": {},
    "big": {"cores": 8, "memory": 16384}
  }
}
```

- `environments` names the sizes of workers. Each value holds [VM options](https://pve.proxmox.com/pve-docs/qm.1.html) that replace those of the template. Memory is in MiB.
- `fingerprint` accepts a self-signed certificate by its SHA-256 fingerprint. Without it, the certificate must be valid.
- `ssh_options` adds options to each `ssh` call. If your machine cannot reach the VMs directly, use `["-J", "root@proxmox.example"]`.

Then connect the pool to it, with `boat-pool-proxmox` on your PATH:

```sh
boat-pool init --backend boat-pool-proxmox --template 9000 --environment pool-workers
boat-pool start @scratch - codex
```

## Differences from Boat

- Time is free, so nothing stops a forgotten worker. Install the [service](../README.md#pause-and-resume) to pause idle ones.
- A paused worker is a VM that is shut down. It keeps its disk until you close it, with no expiry.
- boat-pool does not check for free memory. Make sure that the host has room for each worker.
- Workers join the network of the template. If that is your home network, agents can reach your other devices. To prevent that, put the template's network card in a separate VLAN.
