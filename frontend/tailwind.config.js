/** @type {import('tailwindcss').Config} */
module.exports = {
    content: [
        './src/pages/**/*.{js,ts,jsx,tsx}',
        './src/components/**/*.{js,ts,jsx,tsx}',
        './src/app/**/*.{js,ts,jsx,tsx}',
    ],
    theme: {
        extend: {
            colors: {
                // Raised so dim text (slate-500) stays legible on navy surfaces.
                slate: { 500: '#7f90aa' },
            },
        },
    },
    plugins: [],
}
