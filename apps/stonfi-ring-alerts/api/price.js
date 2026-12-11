import { fetchAsset } from './_lib/stonfi.js'
import { send } from './_lib/http.js'

export default async function handler(req, res) {
  try {
    const url = new URL(req.url, 'http://localhost')
    const address = url.searchParams.get('address')
    if (!address) return send(res, 400, { error: 'address required' })
    const asset = await fetchAsset(address)
    return send(res, 200, {
      contractAddress: asset.contractAddress,
      symbol: asset.symbol,
      name: asset.name,
      price: asset.price,
      decimals: asset.decimals
    })
  } catch (e) {
    return send(res, 502, { error: e.message })
  }
}